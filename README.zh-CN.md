# QQ音乐 · 音乐搭子 for Music Assistant

[English](./README.md)

在 Music Assistant（MA）里使用 QQ 音乐原版音乐搭子页面。你可以聊天、让搭子推荐歌曲、选音色、翻看陪伴日记，直接控制当前播放器的队列。关掉网页后仍可播报歌曲解说。服务端将解说混入 MA 的音乐 PCM 流，解说期间降低音乐音量，结束后恢复。播放器接收一条编码后的音频流，无需支持 announce。

插件目前处于 Alpha 阶段，尚未上架 MA 社区目录。测试需要先连接 QQ 音乐音源，账号也需要有音乐搭子的使用权限。

## 用独立的 MA 实例试用

安装 Python 3 和 Docker，在仓库根目录运行下列命令。准备工具会下载 QQ 原版网页资源，逐个核对 [SHA-256 校验值](qqmusic_musicbuddy/web/assets.json)。请只使用你有权使用的资源。如果已有本地文件，第一条命令可以换成 `python3 tools/prepare_view.py --from-directory /原版文件目录 musicbuddy-view.zip`。

```sh
python3 tools/prepare_view.py --fetch-public-ui musicbuddy-view.zip
docker run --rm --name musicbuddy-ma-test \
  -p 127.0.0.1:18095:8095 \
  --mount "type=bind,source=$PWD/qqmusic_musicbuddy,target=/providers/qqmusic_musicbuddy,readonly" \
  --mount "type=bind,source=$PWD/musicbuddy-view.zip,target=/data/musicbuddy-view.zip,readonly" \
  -e PYTHONDEVMODE=1 \
  ghcr.io/music-assistant/server:2.11 --dev-providers-dir /providers
```

打开 [本地 MA](http://127.0.0.1:18095)，在音乐源里登录 **QQ 音乐**，到 **设置 → 插件** 添加 **QQ音乐 · 音乐搭子**。选好有控制权限的播放器，从侧栏的 **Extras** 打开搭子，打开右上角开关。按 Ctrl+C 可停止临时服务器。

已有 MA 开发环境时，设置 `PYTHONDEVMODE=1`，将 `--dev-providers-dir` 指向仓库根目录，把 `musicbuddy-view.zip` 放进 MA 数据目录。首次载入页面时会校验全部资源。缺包或校验失败时，页面无法加载。仓库中已包含编译好的桥接脚本。

页面固定使用经典模式，不提供陪伴角色切换。

## 设置和点歌

| 设置 | 作用 |
| --- | --- |
| 音乐搭子 | 默认关闭。为当前队列开启搭子，关闭后保留队列。 |
| 播放器 | 在原版播控旁选择 MA 播放器，手机端展开底部选择面板。记住当前账号的选择，不可用的播放器不能选择。切换控制目标，不自动搬移已有队列。 |
| 语音播报 | 在服务端将歌曲解说混入音乐流。 |
| 天气城市 | 填写固定城市后直接获取该城市天气，无需浏览器定位授权；留空则使用定位或网页城市选择。 |
| 音色 | 可在这里选择，也可以在原版页面的「设置」里选择。 |
| 网页控制台 | 默认开启。关闭后拒绝网页请求，后台仍可播报。 |
| 解说音频域名 | 高级选项，限制允许访问的 QQ 解说音频域名。 |

发消息让搭子推荐歌曲，收到回复后查看 MA 待播列表。新推荐会直接替换当前队列，并从返回列表的第一首开始播放，保持推荐顺序。点击聊天或日记里的歌可以直接播放。已在队列中的歌曲会直接切过去，其他歌曲会插到下一首并立即播放。只有歌名时会选取第一个同名结果，可能匹配到其他版本。

开启语音播报后，其他音源的歌曲也会尝试使用 QQ 原版解说。插件用歌名和歌手搜索所选 QQ 音源，并结合版本、歌手、专辑和时长（或一致的 ISRC）确认匹配，再调用原版 `UpdateSongText` 准备解说、请求所选音色的语音。音乐继续由原音源播放，保留封面和歌词。元数据不足、匹配冲突、没有可靠结果或 QQ 未提供语音时跳过。匹配结果缓存 6 小时，未命中缓存 5 分钟；匹配过程中不下载 QQ 的歌曲音频。为其他音源匹配解说不会自动给它追加 QQ 推荐歌单。

快速切歌会取消旧曲目的播报，最新解说只接入当前歌曲和 MA 播放会话。QQ 语音尚未准备好时，会在 25 秒的准备期限内每秒重试，无需等待下一次队列事件。

后台在包含当前歌曲的剩余列表不超过 4 首时，沿用搭子会话自动续推荐并追加到队尾，不打断当前播放，关掉网页或关闭语音也有效。打开中的页面会同步刷新聊天记录和后续建议。续歌使用 QQ 原版的 `intent: continue`，只在队列余量不足时触发；失败后至少间隔 60 秒才会随播放事件重试。关闭搭子、停止播放或切换会话后，旧请求结果不会入队。

聊天等待回复时实时显示 QQ 返回的公开阶段，由原版页面显示「思考中」和耗时。回复查询会等待新数据，不会反复发送聊天消息。绿色歌名使用每条消息自己的歌曲 ID 和类型，历史记录也保留绑定。只有歌名时先匹配当前队列；曲库存在多个同名版本时，需要补充歌手后再点歌。

爱心会读取所选 QQ 账号已有的「我喜欢」，并通过该账号的 SDK 收藏或取消收藏。其他音源的队列歌曲使用当前用户的 MA 收藏。失败时恢复原状态。修改收藏需要 MA 曲库写入权限，不能修改其他用户共享的 QQ 账号。桌面和手机端点击专辑封面，可打开所选播放器的 MA 全屏播放页。

聊天推荐替换待播列表时，临时故障会自动重试，最多尝试 3 次，每次超时 15 秒。已解析的歌曲信息会复用；如果 MA 已经更新了列表，会先检查播放状态，避免重复换单或重启歌曲。切换播放器、会话、开关或手动修改列表后，会取消旧操作的重试。

手机上左滑进入聊天，右滑返回，点击列表图标从底部展开待播列表。HTTPS 定位需要浏览器权限：MA 强制隔离的插件页会先进入本地定位授权页，点击授权并允许浏览器定位后返回原版界面。只有本地授权页在顶层运行，QQ 原版界面仍处于沙箱中。拒绝权限后可以返回天气面板手动选城市。应用内版本由可信外层页面申请权限。

插件设置中提供消息输入框。填写后点保存发送，成功清空；失败时保留表单中的文字，可再次保存重试。留空时保存其他选项不会发送消息。使用 MA 原生设置界面即可，无需重建镜像。

场景按 MA 用户保存。选择不同场景时沿用原版的新对话推荐流程，刷新恢复场景不会额外发起聊天。

## 可选的应用内侧栏

MA 官方前端默认在新标签页打开插件。使用 [前端补丁](integrations/ma-frontend.patch) 后，同源直连的 MA 会在 `/#/qqmusic-musicbuddy` 显示搭子，保留导航和播放器。远程连接和 Ingress 仍按 MA 默认方式打开。补丁适配 [MA 前端 2.17.412](https://github.com/music-assistant/frontend/tree/2.17.412)。在插件仓库根目录用 Bash 或 Zsh 执行以下命令，再将构建生成的 `music_assistant_frontend` 目录部署到测试服务器。

```sh
git clone --depth 1 --branch 2.17.412 https://github.com/music-assistant/frontend.git ../ma-frontend
git -C ../ma-frontend apply "$PWD/integrations/ma-frontend.patch"
mkdir -p ../ma-frontend/public/assets/musicbuddy
cp qqmusic_musicbuddy/web/{connected.html,bridge-host.js,ZOD-LICENSE} ../ma-frontend/public/assets/musicbuddy/
cd ../ma-frontend
pnpm install --frozen-lockfile
pnpm build
```

## 本地验证

安装 Bun 1.3.14、Node.js、Python 3.14 和 uv。在仓库根目录执行以下命令。

```sh
bun install --frozen-lockfile
uv sync --locked
bun run playwright install chromium --only-shell
bun run verify
```

浏览器测试使用模拟回复和静音队列。要用测试数据预览原版界面，先按上面的步骤准备好压缩包，再执行 `MUSICBUDDY_VIEW_DIR="$PWD" bun run preview`，打开 [本地预览](http://127.0.0.1:8896)。CI 还会在 2.11 和 nightly 两个版本上执行 [MA 社区目录检查](https://github.com/music-assistant/community-catalog) 并启动独立的 MA 服务。

## 隐私和兼容性

QQ 登录凭据由 MA 服务端保管。聊天内容、曲目 ID 和开启播报后的解说请求会发给 QQ。开启语音播报后，其他音源曲目的歌名和歌手也会发给所选 QQ 音源以匹配对应歌曲。请妥善保管临时页面链接。城市查询优先使用 QQ，必要时会使用 [Open-Meteo](https://open-meteo.com/) 查询城市和天气。在支持定位的浏览器环境中，授权后插件会将经纬度保留两位小数，交给 [Nominatim](https://nominatim.openstreetmap.org/) 查询城市并交给 Open-Meteo 查询天气。地图数据来自 [OpenStreetMap 贡献者](https://www.openstreetmap.org/copyright)。

插件将 QQ 音乐原版音乐搭子页面接入 MA。插件依赖 MA 内部的 QQ 音乐接口和私有 PCM 流入口，已在 MA 2.11.2 和测试所用的开发版验证。队列仍使用原曲目，保留专辑、封面和歌词信息。播放器已有的音频缓冲可能延迟解说；插件加载前已开始的流会从当前进度重新打开，以接入混音。接口或原版网页升级后，可能需要更新插件。

## 许可证

本项目自行编写的插件和桥接代码采用 [Apache-2.0](LICENSE)。[Zod](qqmusic_musicbuddy/web/ZOD-LICENSE) 保留原许可证。QQ 原版页面资源遵循权利人的条款，请勿将压缩包提交到仓库或放进发布包。
