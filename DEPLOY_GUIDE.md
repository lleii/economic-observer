# 经济观察部署指南

网站使用 [GitHub Pages](https://lleii.github.io/economic-observer/)，仓库为 [economic-observer](https://github.com/lleii/economic-observer)。仓库 Settings → Pages → Build and deployment 的 Source 使用 GitHub Actions。

1. 以 `editions/` 中的期刊为例，为新日期整理并审阅一期数据。保留已发布日期的 JSON。
2. 把 `site-archive/` 中的快照复制到本地构建目录，运行 `python brief-preview/build.py --issues editions --output public`。检查首页、当期精选和日期归档。
3. 把构建产生的新日期 HTML 复制至 `site-archive/`，提交新日期 JSON 和 HTML 到 main。仓库 Actions 中可查部署状态，也可以手动运行工作流。
4. 次日北京时间 07:00 附近查看 Actions 的定时运行。工作流依次采集、生成 `reading-editions/YYYY-MM-DD.json`、构建并保存新的 `site-archive/reading-YYYY-MM-DD.html`，然后部署同一提交。手动勾选“采集并生成今日阅读后发布”可运行完整流程；不勾选时只重新发布已有内容。GitHub 队列和采集耗时可能使上线延后。
5. `data/candidate_run.json` 是采集状态，`data/publication_run.json` 是期刊生成状态；最终以 Actions 的 deploy 成功、线上首页期号及 `issue-YYYY-MM-DD.html` 为准。定时发布不依赖机器人提交再次触发 push 工作流。采集或校验失败会阻止后续部署并保留线上上一期；同日期刊不会被自动重跑覆盖。

本地核验完整流程（在仓库根目录，先安装 `requirements.txt`）：

```sh
python -m unittest discover -s tests -v
python main.py --candidate-pool --days 30
python publish_reading.py
mkdir -p preview-output
cp site-archive/*.html preview-output/
python brief-preview/build.py --issues editions --output preview-output
python publish_reading.py --save-snapshot-from preview-output
```

旧项目 Pages 地址在仓库更名后可能停止提供服务，请将公开书签替换为新网址。
