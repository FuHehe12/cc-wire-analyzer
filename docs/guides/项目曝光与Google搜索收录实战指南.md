---
tags: [cc-wire-analyzer, 开源项目, GitHub-Pages, SEO, Google-Search-Console, 项目曝光]
date: 2026-08-09
source: 本项目 2026-08-09 的真实实施记录
---

# 从“只有一个 V2EX 帖子”到可被 Google 发现：CC Wire Analyzer 实战指南

> 本文记录 2026-08-09 的实施过程，方法可以用在其他项目上。之后有三处变化：260906 起 Pages 自动部署（`pages.yml`）已拆除，官网暂停更新，线上停在 09-06 的内容；英文、日文 README 已于 260925 删除；站点审计脚本移到了 `tools/site/site_audit.py`。文中讲部署的部分是当时的做法。

一个项目已经开源，也有人能通过链接访问，为什么 Google 仍然搜不到？最容易产生的误解是：**“公开”就等于“会被发现”，“被发现”就等于“会被收录”，“被收录”就等于“能排到前面”。** 实际上，这是四个不同阶段。

搜索曝光不是某个神奇开关，而是一条链路：页面先要公开可访问，再让机器看懂，然后给爬虫发现入口，最后才有资格参与搜索排名。

本文用 CC Wire Analyzer 的真实改造作为案例，解释这条链路是怎样建立起来的，以及以后你怎样独立完成同类工作。

## 一、先建立正确的心智模型

**我们这次不是“让 Google 立刻把项目排到第一”，而是把一个只有仓库和帖子入口的项目，改造成一个可抓取、可理解、可验证、可持续传播的公开产品。**

### Google 收录的四个阶段

#### 1. 可访问：网页真的存在

搜索引擎首先要能在不登录的情况下访问页面，并获得正常的 HTTP 响应。这个项目现在有两个公开官网入口：

- 英文：<https://fuhehe12.github.io/cc-wire-analyzer/>
- 中文：<https://fuhehe12.github.io/cc-wire-analyzer/zh/>

这两个页面由 GitHub Pages 托管。它们不是 GitHub 设置页里临时生成的一段内容，而是仓库 `site/` 目录里的静态文件经 GitHub Actions 部署后的结果（当时的做法，260906 起部署已拆除）。

#### 2. 可理解：搜索引擎知道页面讲什么

网页标题、描述、正文、语言声明、规范网址和结构化数据共同告诉搜索引擎：

- 这是 CC Wire Analyzer 的官方网站；
- 它是一款本地开源的 Claude Code HTTP 流量分析工具；
- 支持 Windows 和 macOS；
- 英文页和中文页是同一内容的语言版本，而不是两个互相抄袭的页面；
- 下载入口、代码仓库和产品截图分别在哪里。

#### 3. 可发现：给爬虫一张路线图

网页存在并不代表 Google 马上知道它存在。站内链接、外部文章、`sitemap.xml` 和 Search Console 提交，都能成为发现入口。

#### 4. 可排名：内容与外部信号决定能否靠前

收录只是“进入候选库”，不是获得好排名。真正影响后续排名的还有：搜索词与页面内容的匹配程度、内容质量、外部链接、项目声誉、更新与用户行为等。

Sitemap 能帮助发现网址，Search Console 能帮助诊断和请求抓取，但两者都不能购买或保证排名。

## 二、这次到底做了哪些工作

**最重要的变化不是多放了几个 SEO 标签，而是建立了“仓库 → 官网 → 搜索引擎 → 社区内容”的完整入口体系。**

### 第一层：把 GitHub 仓库本身整理成可信入口

我们先处理了用户进入仓库后第一眼能看到的内容：

- 改进中、英、日三份 README 的首屏说明；
- 明确产品是什么、支持哪些平台、如何下载；
- 把下载链接统一指向 `releases/latest`，避免在文档里写死版本号；
- 修复不真实的 `git clone <this-repo>` 占位命令；
- 补充清晰的安全与信任信息，例如本地录制、无遥测、MIT 代码；
- 更新仓库 About 区域的描述、官网地址和 topics；
- 让 GitHub 正确识别 MIT 根许可证。

为什么重要？Google 可能收录 GitHub 仓库，也可能收录独立官网。即使用户先从文章或搜索结果进入仓库，README 仍然承担“落地页”的职责。

对应的主要公开提交是：

- [`c64dbe7`](https://github.com/FuHehe12/cc-wire-analyzer/commit/c64dbe7) — 官网、README 与基础 SEO
- [`216b10d`](https://github.com/FuHehe12/cc-wire-analyzer/commit/216b10d) — Google 所有权验证文件

### 第二层：建立中英文独立官网

**“官网”不是 GitHub 里另一个看不见的控制页面，它就是仓库中的 HTML、CSS、图片和部署流程。**

这个项目的关系如下：

```text
仓库中的源文件
├─ site/index.html             英文首页
├─ site/zh/index.html          中文首页
├─ site/assets/               CSS、字体、截图、分享图
├─ site/robots.txt             爬虫访问规则
├─ site/sitemap.xml            页面清单
└─ .github/workflows/pages.yml 部署流程（260906 已删除）
          │
          └─ push 到 main 后由 GitHub Actions 部署
                    │
                    ├─ /cc-wire-analyzer/      英文官网
                    └─ /cc-wire-analyzer/zh/   中文官网
```

你之前在 GitHub 设置中找不到“控制中英文页面”的地方，是因为语言切换和页面内容都在源文件里：

- 英文页面：`site/index.html`
- 中文页面：`site/zh/index.html`
- 英文页的“中文”按钮只是链接到 `zh/`
- 中文页的“EN”按钮只是链接回 `../`

GitHub Pages 的 Settings 页面只负责选择发布方式和显示部署状态，不是网页内容编辑器。

### 第三层：给页面补充机器可读的说明

**搜索引擎并不会像人一样只看视觉效果；页面的 `<head>` 是我们给机器写的“身份证和关系说明”。**

英文页和中文页都加入了以下信息。

#### 标题和描述

```html
<title>CC Wire Analyzer — Inspect Claude Code HTTP Requests, Prompts, SSE and Tokens</title>
<meta name="description" content="A local open-source Claude Code HTTP traffic inspector ...">
```

中文页则使用中文用户会搜索的表达，例如“Claude Code 抓包”“HTTP 请求”“系统提示词分析工具”。标题不是堆积关键词，而是同时告诉用户和搜索引擎这个页面能解决什么问题。

#### Canonical：声明规范网址

```html
<link rel="canonical" href="https://fuhehe12.github.io/cc-wire-analyzer/zh/">
```

`canonical` 的作用是声明：如果同一内容能通过多个近似网址访问，我们希望搜索引擎把哪个网址视为主要版本。

#### hreflang：说明中英文对应关系

```html
<link rel="alternate" hreflang="en"
      href="https://fuhehe12.github.io/cc-wire-analyzer/">
<link rel="alternate" hreflang="zh-CN"
      href="https://fuhehe12.github.io/cc-wire-analyzer/zh/">
<link rel="alternate" hreflang="x-default"
      href="https://fuhehe12.github.io/cc-wire-analyzer/">
```

这里有三个关键点：

1. 每个语言页面都要列出自己和另一个语言页面；
2. 两边的声明要互相对应；
3. `x-default` 是语言不匹配时的默认入口，本项目选择英文首页。

Google 官方说明：[`hreflang` 与本地化页面](https://developers.google.com/search/docs/specialty/international/localized-versions)。

#### JSON-LD：说明这是一个软件产品

页面还加入了 `SoftwareApplication` 结构化数据，其中包含：

- 软件名称与用途；
- 官方网址与代码仓库；
- 下载地址；
- 支持的操作系统；
- 截图、许可证和作者；
- 免费软件的 Offer 信息。

结构化数据不是排名捷径。它的价值是减少歧义，让搜索引擎更明确地理解页面中的实体及其关系。

### 第四层：建立 Social Preview

**Social Preview 解决的是“链接被分享时看起来像什么”，不是 Google 是否收录。**

这个项目实际设置了两层分享预览，而且复用了同一张 `1280 × 640` 图片：

1. **GitHub 仓库的 Social Preview**  
   在仓库 `Settings → General → Social preview` 上传。别人分享 GitHub 仓库链接时，GitHub 会提供这张封面。

2. **独立官网的 Open Graph 图片**  
   在 HTML 中写入：

   ```html
   <meta property="og:image"
         content="https://fuhehe12.github.io/cc-wire-analyzer/assets/social-preview.png">
   <meta name="twitter:card" content="summary_large_image">
   ```

   别人分享官网链接时，支持 Open Graph 或 Twitter Card 的平台可以读取这张封面。

GitHub 官方建议 Social Preview 使用 PNG、JPG 或 GIF，文件小于 1 MB；至少 `640 × 320`，最佳显示尺寸为 `1280 × 640`。本项目图片约 509 KB，符合要求。参见 [GitHub Social Preview 文档](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/customizing-your-repositorys-social-media-preview)。

它的重要性在于提升辨识度和点击意愿，尤其是在 V2EX、X、Discord、Slack 等能生成链接卡片的平台；但不要把它理解为直接的 Google 排名因素。

### 第五层：创建 robots.txt 与 Sitemap

**`robots.txt` 管“能不能爬”，Sitemap 管“有哪些值得爬的网址”；两者作用完全不同。**

#### robots.txt

本项目的 `site/robots.txt` 内容是：

```text
User-agent: *
Allow: /

Sitemap: https://fuhehe12.github.io/cc-wire-analyzer/sitemap.xml
```

含义是允许所有爬虫访问，并明确告诉它们 Sitemap 在哪里。

注意：`robots.txt` 不是让页面保密的安全措施。真正的私密内容不能靠 `Disallow` 保护，而应该需要身份验证或根本不公开。

#### Sitemap 是什么

Sitemap 是给搜索引擎看的网址清单。对这个只有两页的小网站，它并非绝对必需，但有三个实际价值：

- 明确列出英文页和中文页；
- 告诉 Google 两页是语言版本关系；
- 可以在 Search Console 中查看 Google 是否读取成功。

本项目的核心结构如下：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:xhtml="http://www.w3.org/1999/xhtml">
  <url>
    <loc>https://fuhehe12.github.io/cc-wire-analyzer/</loc>
    <xhtml:link rel="alternate" hreflang="en"
                href="https://fuhehe12.github.io/cc-wire-analyzer/" />
    <xhtml:link rel="alternate" hreflang="zh-CN"
                href="https://fuhehe12.github.io/cc-wire-analyzer/zh/" />
  </url>
  <!-- 中文网址也有一份对称记录 -->
</urlset>
```

几个常见误区：

- Sitemap 必须使用完整绝对网址，不能只写 `/zh/`；
- Sitemap 只是提示，不保证 Google 一定抓取或收录；
- 不要把登录页、重复页、404 页等不希望出现在搜索结果中的网址塞进去；
- Google 忽略 Sitemap 中的 `<priority>` 和 `<changefreq>`，不需要靠它们“催”Google；
- 小型静态站可以手写，大站应由程序自动生成。

Google 官方说明：[构建并提交 Sitemap](https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap)。

### 第六层：用 Google Search Console 建立所有权

**Search Console 不是替网站“做 SEO”的工具，而是站长与 Google 之间的诊断控制台。**

我们创建的是 URL-prefix 资源：

```text
https://fuhehe12.github.io/cc-wire-analyzer/
```

为什么选 URL-prefix？因为这个项目的网站位于 `fuhehe12.github.io` 下的一个路径，而不是你独立控制 DNS 的根域名。URL-prefix 可以精确覆盖该协议、主机和路径下的网址。

#### 实际验证过程

1. 打开 <https://search.google.com/search-console/>；
2. 添加资源，选择“网址前缀”；
3. 输入完整网址，末尾保留 `/`；
4. 下载 Google 提供的 HTML 验证文件；
5. 把文件部署到网站根路径；
6. 确认公网可访问后点击“验证”。

本项目的验证文件是：

```text
site/google6090d56135bb7ca7.html
```

公网地址是：

```text
https://fuhehe12.github.io/cc-wire-analyzer/google6090d56135bb7ca7.html
```

验证成功后也不要删除这个文件。Google 可能会重新检查所有权，删除后可能失去已验证状态。

Google 官方说明：[验证网站所有权](https://support.google.com/webmasters/answer/9008080)。

### 第七层：提交 Sitemap 并请求收录

所有权验证完成后，我们做了两类操作。

#### 提交整个网站的 Sitemap

在 Search Console 左侧进入“站点地图”，提交：

```text
sitemap.xml
```

Google 已弹出“已成功提交站点地图”的确认。首次状态随后显示“无法抓取”，我们没有盲目重复提交，而是先检查：

- 公网 Sitemap 返回 HTTP 200；
- `Content-Type` 是 `application/xml`；
- XML 结构有效；
- 本地站点审计通过；
- `robots.txt` 没有阻止抓取。

这些证据说明站点端没有复现出错误。对于刚创建的资源，Search Console 的报告可能存在处理延迟；Google 会自动重试，所以当时的合理动作是保留提交并观察，而不是反复删除和重建。

#### 请求两个重点页面编入索引

通过顶部“网址检查”分别检查：

```text
https://fuhehe12.github.io/cc-wire-analyzer/
https://fuhehe12.github.io/cc-wire-analyzer/zh/
```

然后点击“请求编入索引”。两个页面都收到了“已请求编入索引 / 已加入优先抓取队列”的确认。

这只是请求 Google 尽快再看一次，不是收录保证，也不要反复点击。Google 官方说明抓取通常可能需要几天到几周：[请求 Google 重新抓取](https://developers.google.com/search/docs/crawling-indexing/ask-google-to-recrawl)。

## 三、怎样正确理解 Search Console 的状态

**Search Console 的价值不在于显示一个永远绿色的分数，而在于帮助你区分“网站故障”和“Google 还没处理”。**

### “网址不在 Google 上”不一定是错误

新页面通常只是 Google 尚未见过。先运行“实际网址测试”：

- 如果实际网址可编入索引，可以请求收录并等待；
- 如果显示抓取被阻止，再检查 `robots.txt`；
- 如果显示不允许编入索引，检查 `noindex`；
- 如果返回 404、5xx 或重定向异常，先修网站。

Google 官方的 [网址检查工具说明](https://support.google.com/webmasters/answer/9012289) 也强调：实际网址测试通过，只代表页面技术上可能被收录，不保证一定出现在搜索结果中。

### “已提交 Sitemap”与“已抓取 Sitemap”是两件事

提交成功表示 Google 接受了这个地址；读取成功表示 Googlebot 后续真的访问并处理了文件。两者之间可能有时间差。

排查顺序应该是：

1. 浏览器无登录访问 Sitemap；
2. 检查 HTTP 状态码；
3. 检查返回内容是不是 XML，而不是一张 HTML 错误页；
4. 检查其中的网址是否都属于当前资源；
5. 检查 robots 规则；
6. 技术检查无误后等待 Google 更新报告。

### `site:` 搜索只能做快速观察

可以使用：

```text
site:fuhehe12.github.io/cc-wire-analyzer
site:github.com/FuHehe12/cc-wire-analyzer
```

但 `site:` 的结果并不是完整索引数据库。Google 官方建议诊断具体页面时以 Search Console 的网址检查工具为准：[搜索运算符说明](https://developers.google.com/search/docs/monitor-debug/search-operators)。

## 四、以后怎样自己复现这套流程

**最稳妥的顺序是先让站点可靠，再提交给搜索引擎；Search Console 不应该充当网站部署测试工具。**

### 阶段 A：上线前

- [ ] 明确项目的一句话定位和用户会搜索的表达；
- [ ] README 首屏有产品名称、用途、平台、下载与截图；
- [ ] GitHub About 填写简洁描述、Website 和准确 topics；
- [ ] 官网有唯一、清晰的 H1；
- [ ] 每页有独立的 `<title>` 和 description；
- [ ] 页面没有 `noindex`；
- [ ] 重要页面能从首页通过普通链接到达；
- [ ] 多语言页面有正确的 `lang`、canonical 和双向 hreflang；
- [ ] 分享图使用绝对公网 URL；
- [ ] `robots.txt` 和 `sitemap.xml` 可访问。

### 阶段 B：部署与本地验证

当时本项目每次 `site/**` 发生变更并推送到 `main`，`.github/workflows/pages.yml` 就会（260906 起这条流程已拆除）：

1. 检查必需文件；
2. 确认没有 `noindex`；
3. 运行站点审计；
4. 上传静态文件；
5. 部署到 GitHub Pages。

本地可以运行：

```powershell
uv run python tools/site/build_site.py
uv run python tools/site/site_audit.py
```

部署后用 PowerShell 快速检查：

```powershell
Invoke-WebRequest https://fuhehe12.github.io/cc-wire-analyzer/ |
  Select-Object StatusCode, Headers

Invoke-WebRequest https://fuhehe12.github.io/cc-wire-analyzer/sitemap.xml |
  Select-Object StatusCode, Headers, Content
```

GitHub 官方说明：[使用自定义工作流发布 GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)。

### 阶段 C：接入 Search Console

- [ ] 添加与公网地址完全一致的资源；
- [ ] 使用 HTML 文件等方式验证所有权；
- [ ] 验证文件部署成功后再点“验证”；
- [ ] 提交 `sitemap.xml`；
- [ ] 对首页和最重要的页面运行实际网址测试；
- [ ] 必要时各请求一次编入索引；
- [ ] 记录日期，几天后再看，不要每小时重复操作。

### 阶段 D：持续观察

- [ ] Search Console 的“网页”报告是否开始出现已编入索引页面；
- [ ] Sitemap 的“上次读取时间”与发现的网址数量；
- [ ] “效果”报告中开始出现哪些查询词和页面；
- [ ] 官网和仓库的外部引用是否增长；
- [ ] 重要内容更新后，Sitemap 的 `lastmod` 是否真实反映重大修改。

## 五、技术 SEO 做完以后，曝光从哪里来

**Google 不会因为页面技术正确就自动给它流量；技术 SEO 只是铺路，真正的需求信号来自有价值的内容和真实引用。**

下一步最适合 CC Wire Analyzer 的不是把同一篇广告复制到几十个平台，而是写一篇带真实问题与证据的核心文章，再根据社区语境改写开场。

### 中文渠道

- V2EX：适合产品发布、版本进展和真实开发经历；
- 掘金：适合完整技术教程和排障案例；
- 知乎：适合回答“怎样观察 Claude Code 实际 HTTP 请求”等问题；
- SegmentFault / OSChina：适合偏工具、开源与工程实践的文章；
- GitHub Discussions：适合把案例沉淀在项目自己的长期入口。

### 英文渠道

- Hacker News 的 `Show HN`：强调产品解决的独特问题和可验证证据；
- Reddit 中与 Claude Code、Local LLM tooling、developer tools 相关的社区：先阅读各社区自推广规则；
- DEV Community / Hashnode：发布英文技术教程；
- X / Mastodon：用一张真实界面图加一个具体发现，链接到完整案例。

### 推荐的核心文章方向

不要写“我做了一个工具，欢迎 Star”作为主体。更好的题目是：

Claude Code 没显示错误，但标题为什么停止生成？我从原始 HTTP 请求里找到了原因

这类文章先交付一个真实发现，再自然引出工具。读者即使不安装项目也有收获，因此更容易被转发、引用和搜索引擎长期收录。

发布时为不同平台调整摘要和标题，但让所有版本指向同一个官网或 GitHub 仓库。这样分散的社区曝光会汇聚成可识别的外部链接和品牌查询，而不是一批彼此孤立的帖子。

## 六、这次实施的结果与当前待观察项

**基础设施已经完成，接下来最大的变量不再是页面能不能被抓，而是 Google 的处理时间和外部内容是否持续产生真实访问。**

截至 2026-08-09：

- 中英文官网已经上线；
- GitHub Pages 部署成功；
- 仓库 About、Website、topics 和 Social Preview 已设置；
- 页面 title、description、canonical、hreflang、Open Graph、Twitter Card 与 JSON-LD 已完成；
- `robots.txt` 与 `sitemap.xml` 已公开可访问；
- Search Console 的 URL-prefix 资源已验证；
- Sitemap 已成功提交，首次读取状态仍待 Google 自动重试更新；
- 英文与中文首页均已请求编入索引；
- 本地站点审计脚本已验证页面元数据、链接和 Sitemap。

接下来不应该继续反复点击“请求收录”，而应该：

1. 等待数天后检查 Search Console；
2. 发布一篇真正解决问题的案例文章；
3. 从文章和相关社区自然链接回官网或仓库；
4. 根据 Search Console 中真实出现的查询词继续改进页面内容。

## 七、最后要记住的三个区别

**如果只记住三件事，就记住下面三组区别。**

1. **公开 ≠ 被发现**：网页能访问，不代表搜索引擎已经知道它存在。
2. **收录 ≠ 排名**：进入 Google 索引，不代表能在目标关键词下排到前面。
3. **技术入口 ≠ 用户需求**：Sitemap 和 Search Console 负责打通入口；真正让项目获得长期曝光的，是有用的产品、可信的案例和来自真实社区的引用。

最值得持续建设的不是“更多发布渠道”，而是更多别人愿意主动引用的证据与故事。搜索流量只是这种价值被发现后的结果。

## 附录：相关文件与入口速查

| 目的 | 本项目位置或地址 |
|---|---|
| 英文官网源码 | `site/index.html` |
| 中文官网源码 | `site/zh/index.html` |
| 样式与图片 | `site/assets/` |
| 官网分享图 | `site/assets/social-preview.png` |
| 爬虫规则 | `site/robots.txt` |
| Sitemap | `site/sitemap.xml` |
| Google 验证文件 | `site/google6090d56135bb7ca7.html` |
| Pages 部署工作流 | `.github/workflows/pages.yml`（260906 已删除） |
| 本地站点装配与审计 | `tools/site/build_site.py`、`tools/site/site_audit.py` |
| 英文官网 | <https://fuhehe12.github.io/cc-wire-analyzer/> |
| 中文官网 | <https://fuhehe12.github.io/cc-wire-analyzer/zh/> |
| Sitemap 公网地址 | <https://fuhehe12.github.io/cc-wire-analyzer/sitemap.xml> |
| Search Console | <https://search.google.com/search-console/> |

### 官方参考资料

- [GitHub：自定义仓库 Social Preview](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/customizing-your-repositorys-social-media-preview)
- [GitHub：使用工作流发布 Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)
- [Google：构建并提交 Sitemap](https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap)
- [Google：本地化页面与 hreflang](https://developers.google.com/search/docs/specialty/international/localized-versions)
- [Google：验证网站所有权](https://support.google.com/webmasters/answer/9008080)
- [Google：网址检查工具](https://support.google.com/webmasters/answer/9012289)
- [Google：请求重新抓取](https://developers.google.com/search/docs/crawling-indexing/ask-google-to-recrawl)
