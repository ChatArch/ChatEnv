# 更新日志

## 0.2.17 - 2026-12-15

- 提供方可通过 `test_profile(*, profile, home)` 测试已隔离加载的命名配置，原有无参 `test()` 仍然可用。
- 提供方可用 `_test_profile_aliases` 为固定配置声明仅限 `test` 的快捷名。测试前检查跨服务重名、选择冲突和不安全的配置名。

- `chatenv test -t TYPE [PROFILE]` 和 `--profile NAME` 支持按所选服务和名称前缀补全命名配置。补全遵循 `--home` 和 `CHATARCH_HOME`，只列出名称，不读取配置内容或执行测试。

## 0.2.16 - 2026-12-01

- 类型名选择先按 title、storage name 和 alias 做大小写不敏感的精确匹配；仅在该选择词没有精确结果时回退前缀匹配。
- 修复 `chatcrs` 同时选中 CRS 与 Codex 的问题；`crs`/`chatcrs` 和 `codex`/`chatcrs-codex` 各自独立，保留旧别名与原存储目录。
- 补充多选择词、真正重名/前缀歧义及实际 profile 读写隔离回归。

本项目按版本记录对用户可见的 CLI、运行时和发布流程变更。

## 0.2.15 - 2026-10-20

- `chatenv test -t TYPE --profile NAME` 新增显式 profile 选项，兼容 0.2.14 的位置参数；二者同名可同时传入，冲突时明确失败。
- 新增 `EnvStore.load_config(config_cls, profile=None)` 作为后续命令可复用的配置选择与加载入口；provider `test()` 保留无参调用。
- 修复旧 provider 的 `load_from_sources` override 不接受新增 keyword 时的兼容性：active 保留旧调用，named 使用独立的 `load_from_profile` 字段加载入口。
- 命名 profile 的 dotenv 值按字面值读取，关闭进程变量插值，避免 `${VAR}` 意外借用默认进程凭据；既有 active 加载与 store API 默认解析行为不变。

## 0.2.14 - 2026-10-20

- `chatenv test -t TYPE [PROFILE]` 新增可选 profile 位置参数，可直接测试命名配置，不修改 active `.env`。
- 测试前加载所选 home 下的目标配置；不传 profile 时保留 active 文件、进程环境变量与 schema 默认值的回退顺序。
- 命名 profile 仅使用该文件和 schema 默认值，缺字段不再借用 active、进程或上次命令的凭据；不存在的 profile 明确失败。
- `BaseEnvConfig.load_from_sources()` 新增向后兼容的 `include_process_env` 关键字参数，供需要隔离 profile 的调用方使用。

## 0.2.13 - 2026-10-14

- 敏感字段默认完整遮罩：`init` 的 current 提示、默认 `cat` 及 `status --detail` 不再展示长密码/密钥的首尾片段；只有显式 `--no-mask` / 指定正数 visible 才允许主动取值。
- 修复 `mask_secret(..., visible=0)` 使用负零切片时意外追加全部原值的问题；遮罩仅影响展示，原配置及输入保留逻辑不变。
- 补充长值、Unicode、提示隐藏输入、原值保留及默认显示的回归测试。

## 0.2.12 - 2026-10-07

- 新增内置、非敏感的 `ChatArch` typed schema：`CHATARCH_AUTO_PROMPT`（默认字符串 `true`），以 `envs/ChatArch/.env` 作为 active profile，支持 `chatarch` alias 及既有 status/cat/get/set/new/save/use 流程。
- ChatEnv CLI 的缺参自动补问现在按显式 `-i/-I`、进程变量、所选 home 的 ChatArch active profile、默认值的顺序决策，不加载 profile 到进程环境或跨 home 复用字段状态。其他 CLI 仍需自行接入持久化 profile；已支持时可继续共享进程环境变量覆盖。

## 0.2.11 - 2026-08-22

- EnvStore 写入 active profile、named profile 或从 named profile 切换到 active profile 时，统一把生成的 `.env` 文件设为 owner read/write (`0600`)；现有 CLI/API 签名不变，本机 owner 仍可正常编辑。

## 0.2.10 - 2026-08-21

- 将本地命令树实现迁移到 ChatStyle 0.2 的共享 `add_tree_option()` runtime，并新增 `chatenv --tree-brief`；完整树和简略树都直接读取真实 Click 注册表。
- 补齐完整/简略命令树的 CLI、文档和 installed-package CI smoke，同时保留 `--home`、`token` 等现有根选项与命令组。

## 0.2.9 - 2026-08-21

- 放宽 ChatStyle runtime 依赖到 `chatstyle>=0.2.0,<0.3.0`，让 ChatDNS 和其他下游包可以使用 ChatStyle 0.2.0 的共享 Click tree renderer。

## 0.2.8 - 2026-08-12

- 将文档站点迁移到 ChatArch docs custom domain：`https://arch.gh.wzhecnu.cn/ChatEnv/`，并补齐 suffix-mode i18n 英文页面。
- 增加 MkDocs Material emoji renderer baseline 和生成站点 literal `:material-` gate。
- 强化 CI 为 Linux Python 3.10/3.11/3.12 matrix，并增加 installed `chatenv --version` / `chatenv --tree` smoke。
- 强化 PyPI Trusted Publishing workflow：tag 必须匹配包版本，release commit 必须是 `origin/main` ancestor，且使用 GitHub OIDC 发布。
- README / docs 同步真实 `chatenv --tree`，并移除旧 GitHub Pages 域名入口。

## 0.2.7 - 2026-08-11

- 新增 `chatenv.token_refreshers` provider hook：服务包可通过 `chatenv.token_refreshers` entry point 注册 refresh 函数，由 `chatenv token refresh SERVICE PROFILE` 调用并把返回的 opaque runtime values 写入 token-store。
- 将手工 JSON 写入从 `token refresh` 拆出为显式 `chatenv token import`，避免把 token-store 误用成第二个手工维护 secret/env 文件；`refresh` 现在表示由服务登录/刷新逻辑自动生成或更新 runtime token。
- `TokenRefreshResult` 暴露给 leaf package 作为标准返回对象；ChatEnv 仍只负责路径、原子写入、profile 校验和 safe metadata，不解释业务 token 语义。

## 0.2.6 - 2026-08-11

- 收紧 runtime token-store profile 校验：拒绝空值、`.` / `..`、路径分隔符、前后空白和会别名到其他文件名的 profile，避免错误读取或清理其他 profile 的 token/session state。

## 0.2.5 - 2026-08-11

- 新增通用 runtime token-store API：`chatenv.TokenStore` / `chatenv.tokens.TokenStore`，按 `tokens/<Service>/<profile>.json` 管理动态 token/session JSON。
- 新增 `chatenv token refresh|status|list|clear` 通用 CLI；CLI 只输出 token 文件、profile、类型、时间戳和调用方传入的 safe summary，不输出 raw token/cookie/CSRF values。
- 新增 `ChatArchPaths.tokens_dir`，让 env profile 与 token profile 在同一 ChatArch home 下保持一一对应。

## 0.2.4 - 2026-08-11

- 新增顶层 `chatenv --tree`，从 Click 注册命令树生成当前命令面，包含 `--help`、`--version`、`--tree`、`--home` 和所有已注册命令的一行用途说明。
- 为 `--tree` 增加 CLI 合约测试，锁住 `init/new/paste/use/list/status/cat/get/set/save/delete/test` 等真实命令面，并确保没有脚手架示例命令泄漏。
- 将发布 workflow 从 Twine secret 上传迁移为 PyPI Trusted Publisher / GitHub OIDC；该项目的 PyPI Publisher 使用 `(Any)` environment，因此 workflow 不设置 GitHub environment。
- 收紧 MkDocs docs extras 上界，并补充 package URLs 的文档/仓库元数据。
