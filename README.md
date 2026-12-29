# TVBox / 影视仓 单仓源工具包

一套可以自己托管、自动更新的影视源生成方案。核心产物是 `config/tvbox.json`，播放器导入它的直链即可用。

## 三份成品配置怎么选

| 文件 | 内容 | 适合谁 |
| --- | --- | --- |
| `config/tvbox.json` | 全量站点（苹果CMS + csp/JS 爬虫站）+ 直播 + 解析 + 规则 | 最新版 TVBox / 影视仓 / FongMi，网络能正常访问 GitHub |
| `config/tvbox-cms.json` | **精简版**：只保留探活通过的苹果CMS标准接口 + 直播 + 解析 + 规则 | 电视盒子、网络受限或老版本客户端；导入后不会出现一堆 csp 源报错 |
| `config/tvbox-compatible.json` | 2026-11-18 的静态兼容归档（只含苹果CMS/DRPY） | **历史归档，已不再自动更新**，建议改用 `tvbox-cms.json` |

导入地址（把 `<你的用户名>/<仓库名>` 换成自己的）：

```
https://raw.githubusercontent.com/<你的用户名>/<仓库名>/main/config/tvbox.json
# 网络受限设备可改用精简版：
https://raw.githubusercontent.com/<你的用户名>/<仓库名>/main/config/tvbox-cms.json
```

`config/health.json` 是自动更新脚本产出的健康报告，记录每次上游成功/失败、探活通过与剔除的接口、是否触发熔断保护。

---

## 🚀 复制即用（4 步拿到你自己的导入地址）

> 前置：本机装有 `git`，有一个 GitHub 账号。

**第 1 步 —— GitHub 网页新建一个公开空仓库**，比如叫 `my-tvbox-source`（不要勾选初始化 README，保持空仓库）。

**第 2 步 —— 在 `tvbox-source/` 目录执行一键初始化：**

```
bash setup.sh
```

脚本会：初始化 git、配置提交模板、设置本仓库提交身份、生成首次提交。过程中问你用户名和邮箱，回车用默认值也行。

**第 3 步 —— 关联远程并推送（把 `<>` 换成你自己的）：**

```
git remote add origin https://github.com/<你的用户名>/<仓库名>.git
git branch -M main
git push -u origin main
```

> Windows 不想手动输令牌，也可以直接跑 `powershell -ExecutionPolicy Bypass -File .\push_to_github.ps1`（PAT 需勾 `repo` + `workflow` 两项权限）。

**第 4 步 —— 开启自动更新的写权限：**

进仓库 `Settings → Actions → General → Workflow permissions`，勾选 **Read and write permissions** 并保存。否则每 6 小时的自动提交会失败。

✅ 搞定。把上面的导入地址填进 TVBox / 影视仓 / FongMi 的「配置地址 / 订阅地址」，导入即用。

---

## 目录结构

```
tvbox-source/
├── .github/workflows/auto-update.yml   # 每 6 小时自动更新 + 探活 + 熔断保护
├── .gitignore                          # 忽略缓存/临时/系统文件
├── .gitmessage.txt                     # 规范提交信息模板（setup.sh 自动配置）
├── config/tvbox.json                   # 全量成品源，播放器消费这个文件
├── config/tvbox-cms.json               # 精简成品源，仅探活通过的苹果CMS接口
├── config/health.json                  # 上游与站点健康报告
├── config/tvbox-compatible.json        # 历史静态兼容归档（不再更新）
├── scripts/update.py                   # 拉取 → 确定性合并 → 去重 → 探活 → 写回
├── setup.sh                            # 一键初始化 git 仓库
├── upstream.txt                        # 上游源地址列表（你唯一需要维护的入口）
└── README.md
```

## 源地址是怎么来的

一个「源地址」本质就是**一个公网可访问的 JSON 直链**。播放器访问这个 URL，拿到一份规定结构的 JSON，按里面的 `sites`（点播采集）、`lives`（直播）、`parses`（解析）、`spider`（聚合爬虫）去取数据。

三种常见生成方式：

1. **静态直链** —— 手工维护一个 JSON 文件，放到 GitHub raw / Gitee / 自己服务器，把 URL 填进播放器。最简单，但失效要手动改。
2. **服务端动态生成** —— 如 `https://6.180189.com/?source=json&token=xxx`，服务器按请求实时拼装 JSON 返回，可带授权、按地区分发。需要一台服务器和后端程序。
3. **聚合自动更新**（本工具包）—— 维护一份上游列表，脚本定时拉取多个成熟源，按声明顺序确定性合并各段并去重，探活剔除失活的苹果CMS接口，写回配置文件，GitHub Actions 每 6 小时自动跑一次。

## 自动更新的健壮性设计

- **确定性合并**：按 `upstream.txt` 声明顺序合并，修复了原先并发完成顺序不定导致的提交抖动（每轮无意义地改动上百行）。
- **真实探活**：只对苹果CMS标准接口请求 `?ac=list` 并校验返回片单，不误杀依赖客户端引擎的 csp/JS 站点。
- **熔断保护**：若探测到 ≥3 个接口却全部失败，或失败率 > 70%，判定为网络/上游异常，本轮**不剔除任何站点**，保留上一版可用配置。
- **失败保护**：所有上游拉取失败或合并后无站点时，不覆盖现有配置，脚本以非零码退出让 Actions 标红告警。
- **幂等写盘**：去掉时间戳后内容未变则不写文件，避免无意义的自动提交。
- **错峰调度**：cron 设为 `17 */6 * * *`（UTC，避开整点排队高峰），并加 `concurrency` 防止并发覆盖。
- **运行摘要**：每次运行结果写入 Actions 的 Summary 页，上游失败与剔除项一目了然。

## 本地使用

```
python scripts/update.py --dry-run       # 只看合并统计，不写文件
python scripts/update.py                 # 拉取上游并写回
python scripts/update.py --health-check  # 额外探活苹果CMS接口并剔除失活项（工作流默认开启）
python scripts/update.py --timeout 20    # 自定义单次请求超时（秒）
```

## 自定义

- **加源**：编辑 `upstream.txt`，每行贴一个 TVBox 兼容的 JSON 直链，保存推送后工作流会自动合并。
- **改频率**：编辑 `auto-update.yml` 里的 cron，`17 */6 * * *` 表示每 6 小时的第 17 分钟（UTC）。
- **精简站点**：直接改 `config/tvbox.json` 的 `sites` 段删掉不想要的条目；但下次自动合并会重新带来，如需长期排除请从 `upstream.txt` 换源。
- **改提交模板**：编辑 `.gitmessage.txt`；老仓库重跑一次 `git config commit.template .gitmessage.txt` 生效。

## 常见问题排查

**Q：客户端显示「上次同步 xx:xx」，是不是 GitHub 刚更新了？**
不是。那是客户端自己拉取/刷新本地列表的时间；GitHub 那边的更新要看仓库里 `github-actions[bot]` 的提交时间，或看 `config/health.json` 的 `checked_at`。

**Q：源列表里很多「探测不可达」或「可用 8 · 入墙 8」是什么意思？**
「入墙」指影视仓系的站点墙（首页可切换的站点列表），「已入墙 + 可用」的才是真正生效的源。「探测不可达」是客户端从当前网络连不上该接口；同一个接口在电脑网络能通，通常是电视端 DNS、运营商拦截或 HTTPS 证书问题。

**Q：一堆 csp / Guard 源报「配置获取失败：HTTPSStatusError」怎么办？**
这些源不是独立网址，需要客户端联网下载对应的 JS/规则配置文件。客户端拉不到就会报这个错。解决办法任选其一：
1. 直接改用精简版 `config/tvbox-cms.json` 导入地址，只留探活通过的苹果CMS接口；
2. 给电视端换网络（手机热点对比测试）、把路由器 DNS 改成公共 DNS 或开启 DoH；
3. 盒子系统太老缺根证书时，升级客户端或系统证书。

**Q：想立刻更新一次？**
进仓库 `Actions → Auto Update TVBox Source → Run workflow` 手动触发；或修改 `upstream.txt` 推送后自动触发。

**Q：GitHub raw 直链国内访问慢？**
可用 jsDelivr / ghproxy 类加速前缀拼接同一路径，或把仓库定时 `git pull` 到自己 NAS 上本地托管。

## 提交信息规范

`setup.sh` 会把 `.gitmessage.txt` 设为提交模板，之后 `git commit` 不带 `-m` 时自动带出模板。格式 `<type>(<scope>): <subject>`，例如：

```
feat(source): 追加 XX 采集源
fix(script): 修复 JSONC 注释解析
chore: auto update tvbox source [skip ci]
```

## 站点字段速查

| 字段 | 含义 |
| --- | --- |
| `type: 1` | 苹果 CMS 接口，api 形如 `xxx/api.php/provide/vod` |
| `type: 3` | 远程 JS 爬虫，api 指向一个 `spider.js`，由客户端内置 JS 引擎执行 |
| `searchable` | 是否支持搜索 |
| `quickSearch` | 是否支持快速搜索 |
| `filterable` | 是否支持筛选 |
| `categories` | 分类列表 |

## 免责声明

本工具包只做配置的聚合与分发机制，不生产、不存储任何媒体内容。上游地址由使用者自行配置，请遵守所在地法律法规及上游源的服务条款。
