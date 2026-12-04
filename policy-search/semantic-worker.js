import { rank } from './ranking.mjs';

let extractor, corpus, manifest, vectors, norms;
let initializing;
const notify = text => self.postMessage({ type: 'status', text });

async function json(path) {
  const response = await fetch(new URL(path, import.meta.url), { cache: 'no-cache' });
  if (!response.ok) throw new Error(`资源加载失败：${path}`);
  return response.json();
}

async function binary(path, digest, Constructor) {
  const url = new URL(path, import.meta.url);
  url.searchParams.set('v', manifest.corpus_hash);
  const response = await fetch(url);
  if (!response.ok) throw new Error(`索引加载失败：${path}`);
  const buffer = await response.arrayBuffer();
  const hash = [...new Uint8Array(await crypto.subtle.digest('SHA-256', buffer))].map(x => x.toString(16).padStart(2, '0')).join('');
  if (hash !== digest) throw new Error('政策索引正在更新，请稍后重试');
  return new Constructor(buffer);
}

async function initialize() {
  notify('正在载入历年政策库…');
  [corpus, manifest] = await Promise.all([json('policies.json'), json('semantic.json')]);
  if (manifest.corpus_hash !== corpus.corpus_hash || manifest.count !== corpus.records.length) {
    throw new Error('政策库正在更新，请稍后重试');
  }
  [vectors, norms] = await Promise.all([
    binary('vectors.i8', manifest.vectors_sha256, Int8Array),
    binary('norms.f32', manifest.norms_sha256, Float32Array)
  ]);
  if (vectors.length !== manifest.count * manifest.dimensions || norms.length !== manifest.count) {
    throw new Error('政策语义索引不完整');
  }
  notify('首次使用正在加载中文语义模型，完成后浏览器会缓存…');
  const { pipeline, env } = await import('./vendor/transformers.min.js');
  env.allowRemoteModels = false;
  env.allowLocalModels = true;
  env.localModelPath = new URL('./models/', import.meta.url).href;
  env.backends.onnx.wasm.wasmPaths = new URL('./vendor/', import.meta.url).href;
  env.backends.onnx.wasm.numThreads = 1;
  extractor = await pipeline('feature-extraction', 'bge-small-zh-v1.5', {
    dtype: 'q8', device: 'wasm',
    progress_callback: progress => {
      if (progress.status === 'progress' && progress.total) {
        notify(`正在加载语义模型 ${Math.round(progress.progress || 0)}%…`);
      }
    }
  });
  return corpus;
}

let pending, running = false, latestId;
async function drain() {
  running = true;
  while (pending) {
    const request = pending;
    pending = null;
    try {
      if (!initializing) initializing = initialize().catch(error => { initializing = null; throw error; });
      await initializing;
      if (request.id !== latestId) continue;
      notify('正在理解问题，并与历年政策匹配…');
      const embedding = await extractor(manifest.query_prefix + (request.semanticQuery || request.query), {
        pooling: manifest.pooling, normalize: true, truncation: true, max_length: manifest.max_length
      });
      if (request.id !== latestId) continue;
      const results = rank(request.query, corpus.records, { ...request.filters,
        vector: embedding.data, vectors, norms, dimensions: manifest.dimensions,
        minSimilarity: manifest.minimum_similarity });
      self.postMessage({ type: 'results', id: request.id, results, count: corpus.count });
    } catch (error) {
      if (request.id === latestId) self.postMessage({ type: 'error', id: request.id, message: String(error.message || error) });
    }
  }
  running = false;
}
self.onmessage = event => {
  if (event.data.type !== 'search') return;
  pending = event.data;
  latestId = pending.id;
  if (!running) drain();
};
