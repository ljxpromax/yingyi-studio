# 影译 Studio

在 Windows 本机运行的英文影视翻译配音工作台。导入视频后，可识别英文台词、翻译为中文、编辑角色与时间窗、生成目标语言配音，再导出带时间轴的交付包。

Yingyi Studio is a local Windows workbench for dubbing English videos into Mandarin Chinese. It combines offline transcription, translation, editable dialogue timing and system voices, then exports a playable MP4 with selectable subtitles.

[快速启动](#从源码运行) · [桌面构建](DESKTOP.md) · [性能实测](docs/performance.md) · [MIT 许可证](LICENSE)

![影译 Studio Windows 桌面工作台](docs/studio-preview.png)

## 当前主流程

英文视频 → 英文识别 → 简体中文翻译 → Windows 中文配音 → 带中文字幕的 MP4

1. 打开桌面版，导入英文视频。
2. 点击 **生成中文版电影**。软件自动完成英文识别、简体中文翻译、普通中文系统声音朗读和 MP4 合成。
3. 完成后直接 **播放中文成片** 或 **下载中文 MP4**。MP4 内含可选中文字幕，字幕和时间轴也随交付文件保存。

一键流程使用本地引擎和 Windows 系统声音。可以在「人物与音色」中为每个角色选择已安装的中文系统声音，其余角色使用同一个默认声音。重试时会保留现有译文和已核验的配音，修改过或已失效的片段会重新合成。成片标为“机器翻配初稿、待听审”。配音超出时间窗时会保留台词和完整语音，点击「定位超窗台词」可查看可用时长、配音时长和超出的毫秒数。

普通本地识别将对白归为旁白。可以手动分配角色，或导入包含说话人信息的台词。在项目中选择「添加背景音轨」，可把单独准备且有权使用的无对白音乐和音效混入成片。音轨从视频起点对齐，到片尾结束。系统声音的发音、表达和节奏仍需人工听审。

## 从源码运行

需要 Windows x64、Python 3.13、PATH 中的 FFmpeg 和 ffprobe，以及 Windows 英文和简体中文语音包。英文语音用于本地生成演示样片，中文语音用于配音。

在项目根目录用 PowerShell 执行：

~~~powershell
.\install-local-asr.ps1 -Model base.en
.\.venv\Scripts\python.exe scripts\setup_local_translation.py --install-deps
.\start.ps1
~~~

从终端打开 <http://127.0.0.1:8767>。可以先点「载入示例」体验时间轴编辑和配音。关闭服务终端或按 Ctrl+C 可停止服务。桌面窗口的构建方式见 [Windows 桌面版](DESKTOP.md)。

本地 ASR 使用 CPU/int8，初次安装时下载模型。识别模型缓存在 `data/models`；Argos 翻译模型和分句模型缓存在 `data/argos-models` 与 `data/argos-cache`。准备后，一键主流程可以离线运行。

本地转写按块保存检查点，一键配音也会分批保存。若程序中断，重新打开同一项目并重试对应任务，就会复用已经保存的结果。更换转写模型或片源后会重新识别。

本地翻译使用基于 Jörg Tiedemann 和 Santhosh Thottingal 的 OPUS-MT 模型（CC BY 4.0）。小模型适合离线初稿，译文仍需人工校审。来源与署名见 [THIRD_PARTY.md](THIRD_PARTY.md)。

## 使用流程

1. 导入有权处理的视频并选目标语言，或点击「载入示例」。示例画面和英文声音在本机生成，中英台词预先编写，界面会明确标识。
2. 点击「识别台词」，或导入 SRT、VTT、JSON。普通本地 Whisper 不区分说话人；这些台词归入旁白并标注。可手动增加角色、重新分配每句台词。
3. 翻译并校对原文、译文、角色、起止时间。默认“文字”指目标语言译文。
4. 为角色选声音并生成配音。系统声音开箱可用；授权克隆音色需在授权表单中登记后使用。
5. 听审并标记就绪，然后导出。译文过长时只允许有限加速，仍超窗则阻止导出；精简译文或调整时间窗后重新生成，不截断尾字。

编辑译文、原文、时间、角色或音色，会使相关旧配音和旧交付文件失效；改目标语言会清除旧译文。项目自动保存到 `data/projects`，使用版本号防止覆盖并发修改。后台任务失败会保留上次有效状态，支持重试。

## 开源组件与兼容方式

| 环节 | 实现 | 兼容范围 |
| --- | --- | --- |
| 英文转写 | faster-whisper | 本机 CPU/int8，英文识别带片段时间轴 |
| 本地翻译 | Argos Translate / CTranslate2 | 已配置英→简体中文；其他语言需安装对应模型或选择云翻译 |
| 可选多人识别 | WhisperX + pyannote | 可选适配器，未随基础环境安装；需模型访问权限和 `HF_TOKEN` |
| 本地中文发声 | Windows SAPI | 不克隆真人，使用已安装系统声音 |
| 授权跨语言音色 | CosyVoice 官方 FastAPI | 独立服务，通过 HTTP 适配，不混装模型环境 |
| 可选云端 | OpenAI / 兼容 API | 聊天翻译；音频识别、配音与自定义音色还需服务商支持对应接口 |
| 媒体与输出 | FFmpeg / NumPy | 预览转码、片段合成、整片时长混音、角色分轨 |
| 外部工程交换 | SRT / VTT / JSON | pyVideoTrans、VideoLingo 字幕交换；WhisperX、SoniTranslate 片段 JSON 导入 |

兼容指文件格式或接口层面的对接，并不表示在本软件内启动了以上全部项目。没有复制 pyVideoTrans 的 GPL 应用代码，也没有将不同工具的 Python 依赖强行安装到同一环境。具体来源和许可证见 [THIRD_PARTY.md](THIRD_PARTY.md)。

WhisperX/SoniTranslate JSON 示例：

```json
{"segments":[{"start":1.2,"end":3.8,"text":"Welcome back.","speaker":"SPEAKER_00"}]}
```

这里 start/end 单位为秒。影译 `timeline.json` 的 `source_start_ms` / `source_end_ms` 单位为毫秒。相同说话人标签始终绑定同一角色；未知或冲突标签归为旁白。外部 JSON 中的音频路径、克隆凭据与授权声明不会自动取得信任。

## 接入 CosyVoice

1. 按 [CosyVoice 官方说明](https://github.com/QwenAudio/CosyVoice) 在独立 Python 环境安装模型和依赖，确认模型许可符合用途。
2. 在该项目环境启动官方 `runtime/python/fastapi/server.py`，例如 `python runtime/python/fastapi/server.py --port 50000 --model_dir iic/CosyVoice2-0.5B`。请将上游服务限制为本机访问；影译仅允许连接 localhost 地址。
3. 影译设置填写 `http://127.0.0.1:50000`，输出采样率与模型一致（CosyVoice2 常用 24000 Hz；其他模型请核对）。适配器调用 `/inference_cross_lingual`，上传 `tts_text` 和 16 kHz `prompt_wav`，将返回的单声道 PCM16 封装为 WAV。
4. 在角色授权表单选 CosyVoice，填写权利人、用途、期限，上传授权录音和 3–30 秒清晰单人声音样本。参考样本和授权录音仅保存在项目 private 目录，不作为交付文件公开下载。

基础安装不包含 CosyVoice 权重。健康检查会显示服务是否连通；当前适配器测试验证请求及 PCM 格式，实际音色相似度需使用已授权样本在真实模型上试听验收。人物音色来自音轨中的声音，不从面孔推断；画面人物与声音角色的自动关联尚未实现。

## 云端与授权

云端操作由用户在设置中选择，并会将相应音频、文本或授权样本发送到配置的服务。兼容聊天翻译不等于兼容全部音频接口。API Key 仅保留在进程内，重启需重新输入；也可通过 `OPENAI_API_KEY` 环境变量提供。

OpenAI 自定义音色要求账号具有相应权限，并分别提交授权录音和声音样本。无权限、授权过期、音色与授权不匹配时会阻止使用。授权登记用于记录声明与素材，不能代替权利人身份及许可范围的人工核实。

## 输入、输出和验收规则

输入支持含英文音轨的 MP4、MOV、MKV、WebM、AVI；单文件不超过 2 GB、时长不超过 6 小时。浏览器不支持的编码会生成 H.264/AAC 预览副本；原文件和原始时间轴保留。长片处理速度与内存、CPU、模型选择有关，尚未做完整长片性能验收。

导出可选 WAV、M4A、MP3 或 MP4，并附：

- `timeline.json`：原片时间窗、实际配音时间、角色、声音绑定及合成标识。
- `subtitles.srt` / `subtitles.vtt`：目标语言字幕；`sources.srt`：英文原文字幕。
- `whisperx-compatible.json`：以秒计时的英文片段和说话人标签，供外部工具转换使用。
- `quality-report.json`：时间窗、实际文件检查和待关注标记。
- 角色 WAV 分轨、逐句配音和 `delivery.zip` 整包。

WAV 与角色轨为 48 kHz、单声道、PCM 24-bit，从视频起点补静音至片尾。M4A/MP4 使用 AAC 192 kbps；MP3 使用 192 kbps。压缩格式附无损 `dubbing-reference.wav` 作为同步参考；AAC/MP3 可能包含编码延迟。MP4 使用原画面时序和新配音，并标注 AI 合成。

交付前检查所有台词已校审、配音存在、真实音频完整落在对应时间窗内、角色映射有效。音频起点按 48 kHz 采样点放置，整轨时长与原片一致；这属于对白时间同步，不承诺逐音素口型同步。并行发言会混音并标注复核。

导出的主音轨包含目标语言配音，并可混入用户单独提供的背景音轨。此选项支持 WAV、MP3、M4A、AAC、FLAC、OGG 和 Opus。背景音轨较短时，剩余段落只播放配音。人物分轨始终只包含该角色的对白。翻译质量、角色匹配、克隆相似度和自然度仍需人工试听校审。

## 验证和开发

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
node --check app\static\app.js
# 服务运行后，执行真实离线全链路检查：
.\.venv\Scripts\python.exe -X utf8 scripts\smoke_pipeline.py
```

API 文档在 `http://127.0.0.1:8767/docs`。媒体测试实际调用 Windows SAPI 和 FFmpeg；模型适配器的协议测试使用本地模拟响应，不调用付费服务。真实离线全链路报告保存至 `artifacts/smoke-report.json`。


## 参与与许可

欢迎在 Issues 报告可复现的识别、时序和媒体兼容问题。附上 Windows 版本、CPU、FFmpeg 版本和可公开分享的示例素材，便于复现。如果影译对你有用，欢迎点 Star。

项目原创代码采用 [MIT](LICENSE)。模型、FFmpeg、WebView2 和其他第三方依赖遵循各自许可。来源见 [THIRD_PARTY.md](THIRD_PARTY.md)。
