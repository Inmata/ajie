# 第三方组件

管理台随包提供 [Noto Sans SC](https://fontsource.org/fonts/noto-sans-sc) 和 [DM Sans](https://fontsource.org/fonts/dm-sans)，许可均为 SIL Open Font License 1.1。原始许可随安装文件保存在 `_internal/licenses/@fontsource-variable/`。

A 姐是基于 helper 的修改版，调整了运行宿主、插件、管理界面、对话流程及数据存放位置。保留原项目已有的 [非商业使用许可](native/UPSTREAM-LICENSE.txt) 与各组件单独的授权。

原生桥接使用 MinHook 1.3.4，并保留构建所需的源码、头文件、作者信息及原始许可证：

- `native/vendor/minhook-1.3.4/LICENSE.txt`
- `native/vendor/minhook-1.3.4/AUTHORS.txt`
- `native/vendor/minhook-1.3.4/src/hde/` 下的原始版权声明

保留的 DLL 由本项目桥接源码和上述组件构建；不包含微信客户端程序或微信核心 DLL。

微信 4.2.0.12 的构建资料和原生地址配置取自 [Prometheus-first/helper 的 b6d35f4](https://github.com/Prometheus-first/helper/commit/b6d35f41c58c9144a06bf39bfa42cab6193cc5c2)，本项目按现有消息桥接接口作了修改。上游许可随附于 [native/UPSTREAM-LICENSE.txt](native/UPSTREAM-LICENSE.txt)。

图片接收的原图优先策略参考 [Prometheus-first/helper 的 5fc55e1](https://github.com/Prometheus-first/helper/commit/5fc55e1c58c69684ae1aee11d03886fe280ff44c)，本项目在原图失败时回退到普通图，继续跳过仅有缩略图引用的消息。上游许可同上。

图片发送适配自 [Prometheus-first/helper 的原生图片发送](https://github.com/Prometheus-first/helper/blob/bb2df75f19ebc00d5f4fefb1c429a215d0c2d09e/native/image_send.h)，沿用已核对构建的地址和图片暂存流程。上游许可同上。

语音接收参考 [Prometheus-first/helper 的 b6d35f4](https://github.com/Prometheus-first/helper/commit/b6d35f41c58c9144a06bf39bfa42cab6193cc5c2) 的内联 SILK 布局。Windows 包包含 silk-python、sherpa-onnx 和 miniaudio 运行依赖。SenseVoice 模型、本地音色、曲库和个人媒体需自行配置。

桌面管理台使用 Python、Vue、Lucide、pywebview、pystray 以及 WebView2，使用 PyInstaller 构建。安装目录的 `_internal/licenses` 收录随依赖提供的许可证。另见 [silk-python](https://github.com/synodriver/pysilk)（synodriver，BSD）、[proxy_tools](https://github.com/jtushman/proxy_tools)（Jonathan Tushman，MIT）、[ONNX Runtime](https://github.com/microsoft/onnxruntime)（Microsoft，MIT）及 [pywin32](https://github.com/mhammond/pywin32)（Mark Hammond 等，PSF）。

语音发送适配自 [Prometheus-first/helper 的原生语音发送](https://github.com/Prometheus-first/helper/blob/be370c10b3ebe0f725fe173517e2c947d9d2f364/native/voice_send.h)及其 [WAV/SILK 准备实现](https://github.com/Prometheus-first/helper/blob/be370c10b3ebe0f725fe173517e2c947d9d2f364/wxbot_framework/voices.py)。本项目改为在内存中编码并交给现有发送队列；WAV 编码沿用 silk-python。上游许可同上。

合并转发的内嵌记录格式参考 [Prometheus-first/helper 的 028b86a](https://github.com/Prometheus-first/helper/commit/028b86af59b17aaa7c0c3f15a9c72716391ff517)，本项目读取文字、原署名和时间。上游许可同上。

成语接龙的扩展词表来自 [pwxcoo/chinese-xinhua](https://github.com/pwxcoo/chinese-xinhua)，Copyright (c) 2018 PWXCOO，MIT License。仅提取四字词条；固定版本、筛选规则与校验值见 `plugins/idiom_chain/data/README.md`，完整许可证见 `plugins/idiom_chain/data/LICENSE.chinese-xinhua.txt`。

`plugins/_shared/stickers/` 中的「笑不活了」「我先化了」「这对吗」「猫猫震惊」「我裂开了」「你继续」「一句都不想说」「我看看怎么个事」「给您鼓掌」「小丑竟是我」「就这」「当场去世」取自 Google 的 [Animated Noto Emoji](https://googlefonts.github.io/noto-emoji-animation/)。本项目提取动画的一帧并加上中文字幕，这些图片适用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。
