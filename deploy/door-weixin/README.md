# 微信接单部署

适用范围：同一台 Linux 主机上的 Door ERP Compose 项目和独立的 doorbot OpenClaw 用户。没有设置 WEIXIN_INTAKE_TOKEN 时接单接口关闭。既有微信频道和个人会话不等于 ERP 账号绑定。先确认 ERP 的报价 AI 在网页上能正常整理参数；后台调用的是它，不使用 OpenClaw 的模型配置。

## 日常更新（已部署的腾讯云主机）

用 ubuntu 执行 `bash ~/door-erp/update.sh`。先保存网页上尚未提交的内容，切换时服务可能短暂中断。适用于已有 door-erp 容器、默认镜像名、doorbot 链接插件和免密 sudo 的现有发布分支。无需重复初始化、复制密钥或重新绑定。

脚本仅快进更新，涉及服务器配置或数据的差异会停止。依次构建镜像，在隔离容器中检查中文笔画和图框后再切换。检查网页、后端及本机微信接口，只在插件文件变化时备份并重新加载。切换失败时尝试恢复 previous 镜像和本次替换的插件，不回退 Git 工作区或数据库。此流程不代替数据备份，涉及数据库迁移的版本请单独安排。手动快进至指定提交后可执行 `bash ~/door-erp/update.sh --local` 跳过拉取。

插件有变化时，脚本会先以 doorbot 的交互登录环境检查 OpenClaw 和网关，失败则在构建和切换前停止。若提示找不到命令，请用 `sudo -iu doorbot` 进入账号后检查 `command -v openclaw` 和 `command -v node`。退出回到 ubuntu 后重跑同一条更新命令即可，已拉取的提交不需要再手动合并。

## 1. 准备与上线

在 ubuntu 账户下进入**已经更新到本版本**的项目根目录。先备份 .env 和 data，检查服务器上的 Nginx 证书、ERPNext 自定义配置和本地修改。不要用仓库文件覆盖生产用户数据。确认本机 18089 端口未被占用。准备脚本仅为缺少密钥的项目生成新密钥，并将独立凭据和三份插件文件交给 doorbot；不转交 .env。不要打开 shell 调试或分享密钥。

```bash
cd ~/door-erp
bash deploy/door-weixin/prepare.sh
sudo docker compose config -q
sudo docker compose build backend frontend
```

构建成功后在维护时段执行（重建期间 ERP 会短暂不可用）：

```bash
sudo docker compose up -d --force-recreate backend frontend https-proxy
sudo docker compose ps
sudo docker compose exec -T https-proxy nginx -t
```

代理只将微信接单转发入口发布到 127.0.0.1:18089。不要对外开放 18089、18789。若有其他反向代理，禁止外部访问 /api/door-intake/weixin/message。只给可信的操作员使用独立的 Gateway，私聊隔离不能替代系统账号和访问权限隔离。

## 2. 安装本地插件

先运行 `sudo -iu doorbot`。以下均在 doorbot 的普通命令行执行。核对本地插件源码；--force 仅用于确认本地链接来源，若已有同名的其他插件必须先停止核查。若有 plugins.allow 白名单，保留原列表并仅增加 door-weixin。该插件需要会话钩子权限，不需要给模型放开 shell、文件或网络工具。

```bash
openclaw config get session.dmScope
openclaw config get tools.profile
```

应分别为 per-account-channel-peer 和 minimal。微信频道须已处于 running。确认后逐行执行：

```bash
openclaw plugins install --link "$HOME/.config/door-weixin/plugin" --force
openclaw config set plugins.entries.door-weixin.hooks.allowConversationAccess true
openclaw plugins enable door-weixin
openclaw config validate
openclaw gateway restart
openclaw plugins inspect door-weixin --runtime
openclaw channels status
```

检查 message_received 和 before_agent_reply 都已注册。遇到权限警告或钩子缺失先停下排查，不要放开全局权限。后续更新时重新准备文件并重启网关即可。撤回插件：`openclaw plugins disable door-weixin` 后重启网关。停用服务端接收还需撤销 .env 的 WEIXIN_INTAKE_TOKEN 并重建 backend；不要删除正式订单数据。

## 3. 验收

1. 在自己的微信 ClawBot **单独**发送“接单状态”。应收到“西州 ERP 接单服务已连接，表单规则可用。”未出现时不要发送绑定码或客户信息。
2. 登录 ERP → 图纸绘制 → 图纸信息录入 → 新建图纸信息 → 自动识别 → 微信草稿 → 生成绑定码。将整条“绑定 …”私发给已验证的机器人。一次有效，10 分钟过期。不要转发或截图。刷新草稿列表检查“微信已绑定”。已有绑定需在原账号解除，未绑定用户不能发送订单到模型。
3. 测试“杭州张老板，对开门，宽1800高2400，右外开，外包套160”。应一次列出颜色、门扇厚度、正反面款式、外包套款式、正反面拉手、锁体类型、开启机构和指纹锁，并单列待确认的预填产品名称和数量。继续“2号色，门扇厚90，正反面平板，工字形包套，不锈钢镀铜门1樘”，必填项应只剩五金组。选填清单按产品和门型列出订单、规格、五金、结构和安装字段；预填不算确认。每个适用的选填项只提醒一次，不必回复跳过；未答不写入、不覆盖、不阻塞核对。可之后补充。门型变化时仅新增适用的选填项；启用内包套等引出的必填项仍须补齐。测试“查看草稿”以及单独发送“新单”后上下文隔离。
4. ERP 打开空白新单 → 微信草稿 → 载入核对。核对原文和字段后才点“确认填入”，再按原流程保存。载入的是快照，后续微信修改不覆盖已载入表单。历史草稿可手动删除。切换客户或同一客户的不同规格时先单独发“新单”。
5. 支持文字、微信已有转写文本的语音、已下载到 OpenClaw 入站媒体目录的 JPG/PNG/WebP（每张不超过 8 MB，每次不超过 3 张，需要 ERP 端模型支持视觉）。图片只发送给报价模型提取参数，ERP 收件箱不会保存图片文件；需留图的用 ERP 款式或拉手参考图。没有转写的语音需转成文字。只使用获授权资料。

## 微信网页入口

已绑定的私聊中，单独发“网址”只回 ERP 首页 URL；发“菜单”先回入口顺序和接单指令，再按顺序每个网址单发一条，含当前草稿的核对链接（如有）。发“你好”仍返回原来的合并菜单，可对比电脑和手机微信的链接识别。是否可点击由微信客户端决定。旧网关没有分条发送接口时保留合并菜单。

默认首页 https://124.223.87.161/ ，换域名时可在后端环境设置 WEIXIN_ERP_URL 为可信的 HTTPS 首页。只打开聊天窗口不会触发消息。绑定成功、单独发“菜单”“你好”或“ERP”返回入口；北京时间跨日或间隔至少 6 小时的首条普通文字回复附首页。“接单状态”保持原样。

“查看草稿”、菜单和必填项已齐的回复可直达当前草稿。链接仅带随机草稿编号，先正常登录，再按 ERP 账号权限读取。仅载入核对，不自动填表或提交。本机有未保存内容时先显示草稿列表。需同时更新 ERP 前后端。

## 微信打印订货单

绑定后单独发送“生成线稿”或“重新生成线稿”。按当前微信草稿重新校验必填项，使用 ERP 的 DXF 原始图框和表单联动值生成横向 5940 × 4200 白底黑线 JPG，使用 OpenClaw 出站媒体发送。不创建正式订单，不包含仅在网页上修改的内容。修改尺寸时先发修改要求，收到确认后再发打印指令。微信客户端可能压缩图片。

升级时需同时更新 ERP 后端镜像及 doorbot 的本地插件文件并重新加载插件。测试时只用虚构客户，核对正反面、标注、表格及边框；旧插件不接收图片。不得对外开放内部接口。

## 微信效果图

“重新生成线稿图”“是的，生成线稿图”直接打印当前单。常见说法由本地规则识别，其他口语交给接单模型辨别；模型不能授权付费。修改尺寸和出图请分开发送，以免误用旧尺寸。

“生成效果图”先校验本单并提示可能产生费用。5 分钟内单独回复“确认”或“确认生成效果图”才发起渲染，“取消”放弃待确认请求。修改参数、切换订单或模型版本后需要重新确认。使用 ERP 最新启用且有密钥的图生图模型，按当前草稿 DXF 提取正面结构，配合外观参数生成 1 张 2K 预览。不是整张订货单，不自动使用聊天图片，编号色仅供示意。任务进入 ERP 效果渲染记录，不创建正式订单。

正常完成会直接回图。等待超过约 95 秒时任务仍在后台运行，请发“查看效果图”取回本单最新结果，不重新计费。如果切换订单或调整了参数，请到 ERP 查看旧版记录。渲染失败不自动重试。

## 微信效果图订单

- “生成正面效果图订单”：正面替换为效果图，反面保留线稿。
- “生成反面效果图订单”：反面替换为效果图，正面保留线稿。
- “生成正面、反面效果图订单”（也可说“生成正反面效果图订单”）：正反面分别使用对应效果图。

当前微信草稿已生成的对应视图可直接复用。缺图时先列出需要渲染的面和张数，5 分钟内单独回复“确认”才调用模型。等待期间发“查看效果图”取回结果。某一面失败时，重新发送订单指令只会询问缺少的面。修改草稿或切换新单后不套用旧图。

订货单由 ERP 按 DXF 门体范围本地合成，原始黑白线稿和 DXF 保持不变。仅向生图模型传递对应面的线稿和外观参数。图像用于外观确认，实际生产以核对后的 CAD 尺寸为准。

## 数据与测试

插件启用后专用于此网关的微信私聊。不要用于公开客服或不同安全边界的员工共享。绑定码和客户消息会经过微信和 OpenClaw；按业务要求配置聊天记录、日志和备份权限。ERP 按用户隔离，使用 data/weixin_intake.db，草稿和重试回执保留 30 天，在后续访问时清理。解绑不删除历史草稿。草稿需要人工核对，默认规格不代表客户确认。正式订单仍走原表单权限与校验。

本地：在 frontend 运行 `npm run build:intake` 编译共享规则；在 backend 运行 `python -m pytest -q test_door_intake.py test_weixin_intake.py`；项目根目录运行 `node --test deploy/door-weixin/bridge.test.mjs`。使用模拟模型和钩子，不接触真实微信或 ERP 客户数据。

参考：[OpenClaw 对话钩子](https://docs.openclaw.ai/plugins/hooks) · [腾讯微信插件](https://github.com/Tencent/openclaw-weixin/blob/main/README.zh_CN.md)
