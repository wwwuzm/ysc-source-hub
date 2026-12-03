# 配置维护说明

本仓库包含一个定时运行的脚本及其产物，按需部署与维护。

---

## 一、部署到 GitHub（拿到免费域名）

### 1. 创建仓库
在 GitHub 新建一个仓库，例如 `ysc-source-hub`，把本项目所有文件上传进去。

### 2. 开启 GitHub Pages
进入仓库 **Settings → Pages**：
- **Build and deployment → Source** 选择 `Deploy from a branch`
- **Branch** 选择 `main`，目录选择 `/docs`
- 保存

等待 1~2 分钟，你会得到免费域名：

```
https://<你的用户名>.github.io/ysc-source-hub/
```

### 3. 确认 Actions 权限
进入 **Settings → Actions → General → Workflow permissions**，勾选 **Read and write permissions**。
（脚本需要把每天生成的配置提交回仓库）

### 4. 手动触发一次
进入 **Actions** 标签页 → 左侧选「每日更新影视仓源」→ 点 **Run workflow**，等它跑完。
完成后 `docs/config.json` 和 `docs/report.json` 会被更新并提交。

---

## 二、影视仓导入（含电视连不上 GitHub 的解决）

> **重要**：很多电视盒子在国内网络下**无法直接访问 `github.io`**。如果你的电视连不上，
> 不要填 `github.io` 地址，改用下面的**加速直链**——脚本已自动生成，按优先级从上往下试，哪个能加载用哪个。

脚本每次运行会生成 `docs/links.txt`，里面有 6 组可用直链（把 `<你的用户名>` 和仓库名换成你自己的）：

**① 推荐首选 —— gh-proxy 加速（国内最快）**
```
https://gh-proxy.com/https://raw.githubusercontent.com/<你的用户名>/ysc-source-hub/main/docs/config.json
```

**② 备用加速 —— ghfast**
```
https://ghfast.top/https://raw.githubusercontent.com/<你的用户名>/ysc-source-hub/main/docs/config.json
```

**③ CDN —— jsDelivr（稳定，可能有几分钟缓存）**
```
https://cdn.jsdelivr.net/gh/<你的用户名>/ysc-source-hub@main/docs/config.json
```

**④ CDN 备用节点 —— fastly**
```
https://fastly.jsdelivr.net/gh/<你的用户名>/ysc-source-hub@main/docs/config.json
```

**⑤ 分支名备用（万一你的默认分支是 master 而不是 main，把上面的 main 换成 master）**

**⑥ GitHub Pages 原生域名（手机/电脑浏览器能开，电视通常不行）**
```
https://<你的用户名>.github.io/ysc-source-hub/config.json
```

**导入步骤**
1. 打开影视仓 App → 「设置」→「配置地址」
2. 粘贴上面第 ① 条链接 → 确定
3. 如果提示加载失败/内容为空，换第 ② 条、第 ③ 条再试
4. 成功加载后返回首页即可

`docs/links.txt` 会随每天采集自动更新；打开域名根路径 `https://<你的用户名>.github.io/ysc-source-hub/` 也能在网页上直接看到并复制所有直链、可用源清单和采集概况（前提是你能打开这个页面，电视端用 links.txt 里的内容即可）。

### 如何让电视拿到这些直链？
网页打不开也没关系，用下面任一方式把链接弄到电视上：
- 手机能打开网页的话，在手机上打开域名首页，复制对应直链；
- 通过微信/QQ 把 `links.txt` 里的链接发到电视（部分盒子支持扫码或远程输入）；
- 直接在影视仓配置界面用遥控器输入，或借助「广告跳过/投屏输入法」App 辅助输入。

---

## 三、定时更新说明

`.github/workflows/update.yml` 里已配置：

| 触发方式 | 时间 |
| --- | --- |
| 定时 | 每天北京时间 06:00、18:00 各一次 |
| 手动 | Actions 页面点 Run workflow |

敏感提醒：GitHub 的定时任务在高峰期可能延迟几分钟，属正常现象。若长时间未运行，GitHub 会在 60 天无仓库活动时暂停定时任务——本项目每天自动提交，不会触发该限制。

想改采集频率，编辑 `cron` 即可（注意是 UTC 时间，北京时间减 8 小时）。

---

## 四、自定义过滤规则

### 增加候选源
编辑 `config/sources.txt`，每行一个公开接口地址，`#` 开头为注释。脚本会自动展开多仓索引里的小配置。

### 调整过滤关键词
编辑 `config/rules.json`：

| 字段 | 作用 |
| --- | --- |
| `block_name_keywords` | 站点名称命中即剔除（VIP、会员、付费、验证码等） |
| `block_url_keywords` | 接口地址命中即剔除 |
| `block_domain_keywords` | 域名命中即剔除 |
| `block_response_keywords` | 探测响应里出现验证码/请登录等即剔除 |
| `probe_keywords` | 用来测试接口能否返回数据的搜索词 |
| `request_timeout` | 单次请求超时（秒） |
| `max_workers` | 并发探测数，网络差可调小 |
| `max_sites` | 最终保留的最大站点数 |
| `keep_unknown` | 是否保留插件源，设为 `false` 则只留可探测的 HTTP 接口 |

### 黑名单
在 `config/blacklist.txt` 里写死要排除的名称或域名片段，每行一条。

---

## 五、本地运行

```bash
pip install -r requirements.txt
python scripts/collect.py
```

输出：
- `docs/config.json` —— 影视仓配置（sites 数组）
- `docs/report.json` —— 采集报告（可用数、剔除清单、原因）

若本次采集全部失败，脚本会自动沿用上一次的 `docs/config.json`，避免影视仓拿到空配置。

---

## 六、常见问题

**Q：为什么有些源显示「插件」类型？**
影视仓源分两类：HTTP 接口源和插件源（`csp_` / `drpy` 等）。插件源依赖影视仓内置的解析器，没有独立 HTTP 地址可探测，脚本按名称规则过滤后保留，能否正常播放需在影视仓里实际验证。

**Q：导入后部分源看不了？**
影视源本身时效性很强，接口的有效性会随上游站点变动。脚本每天会重新探测剔除失效源，你也可以在影视仓里手动禁用个别源。

**Q：想只保留免费 HTTP 接口？**
把 `rules.json` 里的 `keep_unknown` 改为 `false`，脚本将只保留能实际返回数据的 HTTP 接口。

**Q：电视打开 github.io 一直转圈/加载失败？**
国内电视盒子基本都访问不了 GitHub 域名，属正常现象。改用加速直链（见第二节的 ①②③④），
它们代理的是仓库里的 `docs/config.json`，内容完全一致且随每天采集自动更新。
优先用 gh-proxy，不行再换 ghfast、jsDelivr。注意加速链接里的 `main` 要对应你的默认分支，
不确定分支名就在 GitHub 仓库页面看分支下拉框显示的是 `main` 还是 `master`。

**Q：加速直链会失效吗？**
单个加速服务可能偶尔不稳定，所以脚本一次生成 4 组不同服务商的直链互为备份。
即使某个加速域名临时挂了，换另一个即可，配置内容始终来自你的 GitHub 仓库。

**Q：域名能换成自己的吗？**
GitHub Pages 的 `github.io` 域名免费且够用。如需自定义域名，在仓库根目录添加 `docs/CNAME` 写入你的域名，并在域名商处配置 CNAME 指向 `用户名.github.io`。
