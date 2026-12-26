# 第三方组件

管理台随包提供 Noto Sans SC 和 DM Sans，许可均为 SIL Open Font License 1.1。原始许可保存在 `_internal/licenses/@fontsource-variable/`。[Noto Sans SC](https://fontsource.org/fonts/noto-sans-sc) · [DM Sans](https://fontsource.org/fonts/dm-sans)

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

桌面管理台使用 Python、Vue、Lucide、pywebview 与 pystray，由 PyInstaller 构建。安装目录中的 `_internal/licenses` 保存 Vue 和 Vue 运行时、Lucide 图标，以及各 Python 组件随分发包提供的许可文件。Lucide 文件同时保留 Lucide 和 Feather 的声明。pywin32 的 Win32、COM、PythonWin 等组件按各自随包文件收录。[Vue](https://github.com/vuejs/core) · [Lucide](https://lucide.dev/license) · [pywin32](https://github.com/mhammond/pywin32)

- **Microsoft WebView2 SDK 1.0.3856.49** 随 pywebview 提供 Core、WinForms 和 Loader 库。`_internal/licenses/webview2-1.0.3856.49/` 收录同版 NuGet 包的 `LICENSE.txt` 与 `NOTICE.txt`。运行时使用系统安装的 Microsoft Edge WebView2 Runtime。[Microsoft WebView2 SDK 1.0.3856.49](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3856.49)
- **ONNX Runtime 1.28.2** 的 DLL 来自 sherpa-onnx 1.13.8 使用的 Windows x64 MT Release 归档。`_internal/licenses/onnxruntime-1.28.2/` 收录与该 DLL 同源的 MIT 许可和第三方声明。[sherpa-onnx 1.13.8 的依赖清单](https://github.com/k2-fsa/sherpa-onnx/blob/v1.13.8/cmake/onnxruntime-win-x64.cmake) · [ONNX Runtime DLL 的上游归档](https://github.com/csukuangfj/onnxruntime-libs/releases/tag/v1.28.2)
- **silk-python 0.2.8** 的 PyPI 元数据标注 BSD，发布的 wheel 和源码包未附 Python 封装的独立许可全文。`_internal/licenses/silk-python/SILK-SDK-LICENSE.txt` 收录其源码仓库中可核实的 Skype SILK SDK 源文件许可声明。Python 封装的发布版许可全文待上游提供。[PyPI 0.2.8](https://pypi.org/project/silk-python/0.2.8/) · [Skype SILK SDK 源文件声明](https://github.com/synodriver/pysilk/blob/f0c7281cc1b703c74204c781e6c1f5a463090b8f/silk/src/SKP_Silk_SDK_API.h)
- **proxy_tools 0.1.0** 的 PyPI 元数据标注 MIT，上游源码仓库的许可文件标注 BSD，并列出 Armin Ronacher 和 Jonathan Tushman 的版权。`_internal/licenses/proxy_tools/UPSTREAM-BSD-LICENSE.txt` 保存该上游文件。发布版源码包未附许可文件，0.1.0 的适用文本待上游确认。[PyPI 0.1.0](https://pypi.org/project/proxy_tools/0.1.0/) · [上游仓库 BSD 文本](https://github.com/jtushman/proxy_tools/blob/db43f1e35d4f90a65c5a4d56d9e9af88212ec6e6/LICENSE.txt) · [上游澄清事项](https://github.com/jtushman/proxy_tools/issues/2)

语音发送适配自 [Prometheus-first/helper 的原生语音发送](https://github.com/Prometheus-first/helper/blob/be370c10b3ebe0f725fe173517e2c947d9d2f364/native/voice_send.h)及其 [WAV/SILK 准备实现](https://github.com/Prometheus-first/helper/blob/be370c10b3ebe0f725fe173517e2c947d9d2f364/wxbot_framework/voices.py)。本项目改为在内存中编码并交给现有发送队列；WAV 编码沿用 silk-python。上游许可同上。

合并转发的内嵌记录格式参考 [Prometheus-first/helper 的 028b86a](https://github.com/Prometheus-first/helper/commit/028b86af59b17aaa7c0c3f15a9c72716391ff517)，本项目读取文字、原署名和时间。上游许可同上。

成语接龙的扩展词表来自 [pwxcoo/chinese-xinhua](https://github.com/pwxcoo/chinese-xinhua)，Copyright (c) 2018 PWXCOO，MIT License。仅提取四字词条；固定版本、筛选规则与校验值见 `plugins/idiom_chain/data/README.md`，完整许可证见 `plugins/idiom_chain/data/LICENSE.chinese-xinhua.txt`。

`plugins/_shared/stickers/` 中的「笑不活了」「我先化了」「这对吗」「猫猫震惊」「我裂开了」「你继续」「一句都不想说」「我看看怎么个事」「给您鼓掌」「小丑竟是我」「就这」「当场去世」取自 Google 的 [Animated Noto Emoji](https://googlefonts.github.io/noto-emoji-animation/)。本项目提取动画的一帧并加上中文字幕，这些图片适用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。
