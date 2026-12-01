# 开源选型与依赖边界

核对基于项目官方仓库与接口代码，2026-10-21。项目代码许可证和模型权重许可证是两个独立事项，部署时应保存所采用版本的许可文件。

| 组件 / 参考项目 | 官方来源 | 集成方式与许可说明 |
| --- | --- | --- |
| faster-whisper | https://github.com/SYSTRAN/faster-whisper | Python 依赖，MIT；缓存 Whisper 转换模型 |
| CTranslate2 | https://github.com/OpenNMT/CTranslate2 | ASR / 翻译推理依赖，MIT |
| Argos Translate | https://github.com/argosopentech/argos-translate | Python 本地翻译依赖，MIT / CC0；模型包自带许可单独保留 |
| Argos 模型索引 | https://github.com/argosopentech/argospm-index | 使用官方 en→zh 模型下载地址，保存 metadata 与 SHA256 |
| WhisperX | https://github.com/m-bain/whisperX | 可选适配器与 JSON 交换，BSD-2-Clause；pyannote 模型访问条件另计 |
| CosyVoice | https://github.com/QwenAudio/CosyVoice | 独立 HTTP 服务；官方仓库 Apache-2.0，权重按所用模型卡核对 |
| FFmpeg | https://ffmpeg.org/legal.html | 调用电脑现有程序；许可取决于该二进制编译配置，发行打包须检查 |
| pyVideoTrans | https://github.com/jianchang512/pyvideotrans | GPL-3.0；仅交换 SRT 文件，没有复制或捆绑应用代码 |
| SoniTranslate | https://github.com/R3gm/SoniTranslate | Apache-2.0；交换带 start/end/text/speaker 的片段 JSON |
| VideoLingo | https://github.com/Huanshere/VideoLingo | Apache-2.0；通过字幕交换接入，不依赖其应用运行环境 |
| Linly-Dubbing | https://github.com/Kedreamix/Linly-Dubbing | Apache-2.0；调研参考，没有捆绑 |
| F5-TTS | https://github.com/SWivid/F5-TTS | 未集成；代码 MIT，仓库标明预训练权重 CC-BY-NC，不能仅凭代码许可推定商业使用权 |

本项目独立实现 HTTP 和数据格式适配器，未复制上述完整应用。Windows SAPI 是操作系统组件，云服务不属于本地开源依赖。基础 Python 依赖还包括 FastAPI（MIT）、Uvicorn（BSD-3-Clause）、HTTPX（BSD-3-Clause）、NumPy（BSD-3-Clause）和 python-multipart（Apache-2.0）。安装环境中的实际第三方许可保留在各包的 dist-info / 许可文件中。

本机使用的 Argos English–Chinese 1.9 模型包 README 说明其原始 OPUS 模型采用 **CC-BY 4.0**。署名：**Jörg Tiedemann 和 Santhosh Thottingal**，*OPUS-MT — Building open translation services for the World*，EAMT 2020，Lisbon, Portugal。官方包来源：https://argos-net.com/v1/translate-en_zh-1_9.argosmodel 。原始 README.md 与 metadata.json 保存在 `data/argos-models/translate-en_zh-1_9`，下载 SHA256 保存于 `data/argos-cache/installation.json`。

桌面外壳使用 Microsoft Edge WebView2 SDK。构建脚本从 [NuGet](https://www.nuget.org/packages/Microsoft.Web.WebView2/) 下载固定版本、校验 SHA-256，并随生成包保留 WebView2 的 LICENSE 和 NOTICE。
