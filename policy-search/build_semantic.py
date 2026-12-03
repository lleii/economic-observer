"""Build reusable Chinese semantic vectors and self-host browser inference assets."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import time

import numpy as np
import onnxruntime as ort
import requests
from tokenizers import Tokenizer


MODEL = 'Xenova/bge-small-zh-v1.5'
REVISION = '75c43b069aac4d136ba6bc1122f995fedcfd2781'
MODEL_SHA256 = '15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc'
ORT_WEB = '1.22.0-dev.20250409-89f8206ba4'
DIMENSIONS = 512
QUERY_PREFIX = '为这个句子生成表示以用于检索相关文章：'


def download(url, path, expected=None):
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + '.part')
        for attempt in range(3):
            try:
                with requests.get(url, stream=True, timeout=(20, 180)) as response:
                    response.raise_for_status()
                    with temporary.open('wb') as stream:
                        for chunk in response.iter_content(1024 * 1024):
                            stream.write(chunk)
                temporary.replace(path)
                break
            except requests.RequestException:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if expected and digest != expected:
        raise ValueError('Model checksum mismatch: ' + path.name)
    return digest


def prepare(cache, output):
    model = cache / REVISION / 'model'
    for name in ('config.json', 'tokenizer.json', 'tokenizer_config.json',
                 'special_tokens_map.json', 'vocab.txt', 'onnx/model_quantized.onnx'):
        download(f'https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}', model / name,
                 MODEL_SHA256 if name.endswith('.onnx') else None)
    destination = output / 'models/bge-small-zh-v1.5'
    shutil.copytree(model, destination, dirs_exist_ok=True)
    vendor = output / 'vendor'
    vendor.mkdir(parents=True, exist_ok=True)
    downloads = {
        'transformers.min.js': 'https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.8.1/dist/transformers.min.js',
        'TRANSFORMERS-LICENSE.txt': 'https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.8.1/LICENSE',
        'ONNX-LICENSE.txt': 'https://cdn.jsdelivr.net/gh/microsoft/onnxruntime@v1.22.0/LICENSE',
    }
    for name in ('ort-wasm-simd-threaded.jsep.mjs', 'ort-wasm-simd-threaded.jsep.wasm'):
        downloads[name] = f'https://cdn.jsdelivr.net/npm/onnxruntime-web@{ORT_WEB}/dist/{name}'
    for name, url in downloads.items():
        download(url, cache / 'vendor' / name)
        shutil.copyfile(cache / 'vendor' / name, vendor / name)
    (output / 'MODEL-LICENSE.txt').write_text(
        'Chinese embedding model: BAAI/bge-small-zh-v1.5 (MIT).\n'
        f'ONNX conversion: {MODEL}, revision {REVISION}.\n'
        'Model: https://huggingface.co/BAAI/bge-small-zh-v1.5\n'
        'Transformers.js 3.8.1 (Apache-2.0); ONNX Runtime Web (MIT).\n', encoding='utf-8')
    return model


def session(model):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    return ort.InferenceSession(str(model / 'onnx/model_quantized.onnx'),
                                sess_options=options, providers=['CPUExecutionProvider'])


def encoder(model):
    tokenizer = Tokenizer.from_file(str(model / 'tokenizer.json'))
    tokenizer.enable_truncation(max_length=256)
    tokenizer.enable_padding(pad_id=0, pad_token='[PAD]')
    runtime = session(model)
    names = {x.name for x in runtime.get_inputs()}

    def encode(texts):
        batch = tokenizer.encode_batch(texts)
        inputs = {'input_ids': np.asarray([x.ids for x in batch], dtype=np.int64),
                  'attention_mask': np.asarray([x.attention_mask for x in batch], dtype=np.int64),
                  'token_type_ids': np.asarray([x.type_ids for x in batch], dtype=np.int64)}
        result = runtime.run(None, {k: v for k, v in inputs.items() if k in names})[0][:, 0, :]
        return result / np.maximum(np.linalg.norm(result, axis=1, keepdims=True), 1e-12)
    return encode


def build(output, cache):
    assets = output / 'policy-search'
    corpus = json.loads((assets / 'policies.json').read_text(encoding='utf-8'))
    model = prepare(cache, assets)
    store = sqlite3.connect(cache / REVISION / 'vectors.sqlite3')
    store.execute('CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, value BLOB NOT NULL)')
    records = corpus['records']
    vectors = np.zeros((len(records), DIMENSIONS), dtype=np.int8)
    missing = []
    for index, row in enumerate(records):
        cached = store.execute('SELECT value FROM vectors WHERE key=?', (row['text_hash'],)).fetchone()
        if cached and len(cached[0]) == DIMENSIONS:
            vectors[index] = np.frombuffer(cached[0], dtype=np.int8)
        else:
            missing.append(index)
    print(f'Semantic vectors: {len(records) - len(missing)} cached, {len(missing)} to encode', flush=True)
    if missing:
        encode = encoder(model)
        for start in range(0, len(missing), 24):
            indices = missing[start:start + 24]
            batch = encode([records[i]['text'] for i in indices])
            quantized = np.clip(np.rint(batch * 127), -127, 127).astype(np.int8)
            for index, vector in zip(indices, quantized):
                vectors[index] = vector
                store.execute('INSERT OR REPLACE INTO vectors VALUES (?, ?)', (records[index]['text_hash'], vector.tobytes()))
            if start % 480 == 0:
                store.commit()
                print(f'Encoded {min(start + 24, len(missing))}/{len(missing)} policies', flush=True)
        store.commit()
    store.close()
    norms = np.linalg.norm(vectors.astype(np.float32), axis=1).astype('<f4')
    if not np.all(norms > 0):
        raise ValueError('Invalid zero semantic vector')
    vectors.tofile(assets / 'vectors.i8')
    norms.tofile(assets / 'norms.f32')
    manifest = dict(version=1, model=MODEL, revision=REVISION, pooling='cls', dimensions=DIMENSIONS,
                    query_prefix=QUERY_PREFIX, max_length=256, minimum_similarity=0.54,
                    count=len(records), corpus_hash=corpus['corpus_hash'],
                    vectors_sha256=hashlib.sha256(vectors.tobytes()).hexdigest(),
                    norms_sha256=hashlib.sha256(norms.tobytes()).hexdigest())
    (assets / 'semantic.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    print(f'Semantic index ready: {len(records)} policies, {vectors.nbytes / 1024**2:.1f} MiB of vectors', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cache', type=Path, default=Path('.semantic-cache'))
    args = parser.parse_args()
    build(args.output, args.cache)
