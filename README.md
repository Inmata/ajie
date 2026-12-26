# A 姐 · Ajie

一个在 Windows 上运行的微信群机器人。你可以只让她回艾特，也可以按群给她加上查询、记忆、画图、语音和小游戏。账号、人格、模型、插件与任务记录放在同一个桌面管理台里。

**首个正式版还未发布。** 正在准备 `1.0.0-rc.1`，当前分支保留给正式版本。要查看可运行的源码、桌面截图与安装说明，请进入 **[develop · 开发版](https://github.com/Inmata/ajie/tree/develop#readme)**。

## 从哪里开始

| 想做什么 | 入口 |
| --- | --- |
| 运行管理台，先试聊、再决定是否接微信 | [开始使用](https://github.com/Inmata/ajie/blob/develop/README.md) |
| 看看怎样为一个群单独开关功能 | [插件和开发接口](https://github.com/Inmata/ajie/blob/develop/docs/插件开发.md) |
| 了解本机语音、图片和曲库的存放方式 | [媒体资源](https://github.com/Inmata/ajie/blob/develop/docs/媒体资源.md) |
| 检查有没有漏答，比较新旧回复哪句更好 | [Ajie Eval](https://github.com/Inmata/ajie/blob/develop/eval/README.md) |

新实例默认不保存群聊历史。打开管理台不会主动接管微信。备份和个人配置留在本机，真实记录、媒体与密钥请勿提交到仓库。

## 版本与来源

日常改动在 `codex/*` 分支开发，经过集成验证后进入 `develop`。通过候选版本验收后才会更新 `main` 并标记正式版本。

本项目从 helper 独立重构，沿用上游的非商业使用限制。原始声明见 [上游许可](https://github.com/Inmata/ajie/blob/develop/native/UPSTREAM-LICENSE.txt) 和 [第三方组件](https://github.com/Inmata/ajie/blob/develop/THIRD_PARTY_NOTICES.md)。
