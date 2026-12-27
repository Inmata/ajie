![A 姐 · Ajie，一个在 Windows 上运行的微信群机器人](docs/images/hero.png)

<p align="center">
  <a href="#快速开始"><strong>快速开始</strong></a> ·
  <a href="https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/%E4%BD%BF%E7%94%A8%E6%8C%87%E5%8D%97.md">使用指南</a> ·
  <a href="https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/%E5%8A%9F%E8%83%BD%E6%B8%85%E5%8D%95.md">功能清单</a> ·
  <a href="https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/CHANGELOG.md">更新记录</a>
</p>

**A 姐是一个可以自己设定性格的微信群机器人。** 朋友群里陪大家接梗，学习群里把没听懂的那一步再讲一遍。哪个群能查资料、谁能用群聊总结、要不要记住前面的聊天，都由你决定。

桌面管理台把试聊、插件、群公告和每条回复的来龙去脉放在一起。第一次打开不会接管微信，新实例默认只启用艾特对话，关闭聊天记录。

![桌面管理台，查看启用的群、插件、对话模型、收发量和最近的回复](docs/images/overview.png)

*本页截图均使用虚构账号与模拟消息，图中的时间和用量是演示数据。*

## 快速开始

**1.0.0-rc.3 体验版**　适用于 Windows 10 / 11 x64，需要 Microsoft Edge WebView2。源码在 [develop](https://github.com/Inmata/ajie/tree/develop)，首个正式版和公开安装包尚未发布。

- **已拿到体验包**　核对包的来源和随附校验值。完整解压 ZIP，保留 `_internal` 文件夹，双击 `Ajie.exe`。使用 MSI 安装后，从开始菜单打开 **A 姐**。
- **从源码体验**　按[源码运行步骤](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/%E4%BD%BF%E7%94%A8%E6%8C%87%E5%8D%97.md#%E4%BB%8E%E6%BA%90%E7%A0%81%E8%BF%90%E8%A1%8C)准备 Python 和 Node.js。预览管理台可以不填密钥，也不需要登录微信。

打开后点 **认识一下**，给她取个名字，选模型，试聊几句。没准备好的步骤可以跳过。如果只想先看看，点 **先看看管理台**。

![初次设置欢迎页，提供引导、直接进入管理台和从本机备份恢复三个入口](docs/images/welcome.png)

准备好后再选择微信账号和群。接入需要兼容的电脑微信、机器人账号的原始 ID 和目标群 ID。确认账号和允许收发的群后，到 **运行概览** 手动启动。详见[接入微信](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/%E4%BD%BF%E7%94%A8%E6%8C%87%E5%8D%97.md#%E6%8E%A5%E5%85%A5%E5%BE%AE%E4%BF%A1)。

## 同一个 A 姐，每个群都可以不同

| 你想让她做什么 | 在哪里设置 |
| --- | --- |
| 听听她会怎么接这句话 | **人格与试聊** 里直接试草稿。满意再保存，也可以留几份预设慢慢挑。 |
| 在一个群查资料，在另一个群安静些 | **插件中心** 里按群开启联网、识图、改图、语音、点歌等能力。17 个内置插件可以独立查看依赖和生效范围。 |
| 给熟人设称呼，用特定音色回话 | **群与成员** 里管理人物关系、群音色和成员固定语音。 |
| 调整联网搜索等多久 | **模型连接 → 联网与看图** 里设上限。模型写作和搜索分别计时，详见[等待时间](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/%E4%BD%BF%E7%94%A8%E6%8C%87%E5%8D%97.md#%E7%AD%89%E5%BE%85%E6%97%B6%E9%97%B4)。 |
| 发一条开场白 | **群公告** 里选群、写稿、看预览。保存草稿只留在本机，确认列入待发后才会在下次启动时尝试发送。 |

![群公告，左边写文稿并选择群，右边预览群友会看到的消息](docs/images/announcements.png)

联网、图片和语音等功能需要相应的服务或[本机资源](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/%E5%AA%92%E4%BD%93%E8%B5%84%E6%BA%90.md)。在群里发 `/help` 可以看自己能用的命令。

## 查一条回复

**“她说去查了，后来呢？”** 在最近任务旁点 **追踪**，就能从这条消息一路看到最后一次提交。

![回复追踪，沿流程图查看分段交付，并区分后台提交和微信实收](docs/images/reply-trace.png)

- **流程图** 显示哪些插件接了任务，调用过哪些模型和工具，哪一步跳过、失败或重试。
- **耗时瀑布** 分开看进度提醒、首条正文和完整交付。没有微信收件记录时，会标明后台确认的时间。
- **对话现场** 需要另行开启。可以核对当时引用了谁、实际给模型看了什么、最后发出了哪几段。

讲得好的回答也值得留下。标记 **优秀** 或 **问题**，就能在本机冻结现有材料，加入待办，换版后[隔离回放](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/%E4%BD%BF%E7%94%A8%E6%8C%87%E5%8D%97.md#%E6%9F%A5%E4%B8%80%E6%9D%A1%E5%9B%9E%E5%A4%8D)。

## 数据与使用范围

聊天库、个人设置和备份保存在本机。试聊和群回复会将相关内容发给配置的模型，使用工具时相应资料也会发给工具服务。请先征得相关人员同意，再开启聊天记录和现场保存。反馈问题时使用脱敏导出。

项目由 helper 独立重构，沿用[上游非商业使用限制](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/native/UPSTREAM-LICENSE.txt)。使用和分发前请查看[第三方组件说明](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/THIRD_PARTY_NOTICES.md)。

[反馈问题](https://github.com/Inmata/ajie/issues)时，请附上版本号和复现步骤。截图里请遮住账号、群名、聊天内容和密钥。

[开发验收](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/DEVELOPMENT.md) · [开发插件](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/%E6%8F%92%E4%BB%B6%E5%BC%80%E5%8F%91.md) · [回复评测](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/eval/README.md) · [管理接口](https://github.com/Inmata/ajie/blob/v1.0.0-rc.3/docs/management-contract.md)
