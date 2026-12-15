# 南工大教务处通知云端每日早报（GitHub Actions + Gemini + 苹果提醒事项）

每天早上 **9:00 左右**（北京时间）在 GitHub 云端自动抓取[南京工业大学教务处公告通知](https://jwc.njtech.edu.cn/index/ggtz.htm)，由 **Gemini API** 从本科生视角筛选并总结「发生了什么」与「你可以做什么」，通过 **Bark** 推送早报到 iPhone，同时输出 `output/latest.json` 供 **iPhone 快捷指令**自动写入**苹果「提醒事项」**。

- **零费用**：GitHub Actions 公开仓库免费额度充足 + Gemini API 免费额度 + Bark 免费。
- **零第三方 Python 依赖**：仅使用 Python 3 标准库，云端秒级启动、不依赖 `pip`。
- **关机照常跑**：完全运行在 GitHub 云端，不受本地电脑开关机或 VPN 影响。

---

## 第一步：3 分钟上传到 GitHub（无需本地安装 Git）

1. 登录 GitHub，点击右上角 **`+` → `New repository`**。
2. 仓库名填 `njtech-jwc-notifier`，可见性选择 **`Public`（公开）**，然后点击 **`Create repository`**。
   > **为什么建议选 Public？**
   > 公开仓库里只有代码和学校官网公开通知的摘要，**不会包含任何密钥**（API Key 全部存放在加密的 GitHub Secrets 中）。公开仓库可以让 iPhone 快捷指令直接无密钥读取 `output/latest.json`，配置最省心。
3. 在新仓库页面点击 **`uploading an existing file`**（或 **`Add file` → `Upload files`**）：
   - 将本地文件夹里的 `notifier.py`、`README.md`、`data` 文件夹、`output` 文件夹直接拖进网页。
   - 点击底部绿色按钮 **`Commit changes`**。
4. **单独创建工作流文件**（因为浏览器拖拽容易漏掉以点开头的 `.github` 隐藏文件夹）：
   - 在仓库主页点击 **`Add file` → `Create new file`**。
   - 在顶部文件名输入框输入：
     ```text
     .github/workflows/daily_digest.yml
     ```
     （输入 `/` 后 GitHub 会自动创建对应文件夹。）
   - 将本地 `.github/workflows/daily_digest.yml` 的全部内容粘贴进去，点击右上角 **`Commit changes...`** 保存。

---

## 第二步：配置 GitHub Secrets（安全存放 API Key）

进入仓库顶部的 **`Settings` → 左侧 `Secrets and variables` → `Actions` → `New repository secret`**，添加以下两个密钥：

| Secret 名称 | 是否必填 | 填写内容 |
| --- | --- | --- |
| `GEMINI_API_KEY` | **必填** | 你的 Google AI Studio / Gemini API Key |
| `BARK_KEY` | 推荐填写 | iPhone 免费安装 **Bark**（App Store 搜索 `Bark - 给你的iPhone发推送`），打开后复制示例链接 `https://api.day.app/<这一段就是你的Key>/...` 中的 Key（直接填整条链接也支持） |

> 提示：如果不装 Bark，只用下面第四步的 iPhone 快捷指令，同样能在早上收到系统通知并写入「提醒事项」。

---

## 第三步：立即手动测试一次

1. 点击仓库顶部 **`Actions`** 标签页（如果提示启用 Workflows，点绿色按钮启用）。
2. 在左侧点击 **`南工大教务通知每日早报`**。
3. 点击右侧 **`Run workflow`** 下拉按钮（平时测试时可以勾选 `force_digest`，首次运行不勾也会自动汇总最近 14 天通知），再点绿色的 **`Run workflow`**。
4. 等待约 15～30 秒运行变绿：
   - 手机上的 **Bark** 会立刻收到第一份早报汇总；
   - 点进这次 Actions 运行记录，页面下方会直接展示排版好的 Markdown 早报与待办表；
   - 仓库里的 `output/latest.json` 会自动更新为最新 JSON。

> **想调整推送策略？**
> - 默认每天有新通知时推送，无新通知时静默不打扰。如果你希望“没新通知也每天早上收到一条静音签到”，打开 `.github/workflows/daily_digest.yml` 把 `PUSH_WHEN_EMPTY: 'false'` 改成 `'true'` 即可。
> - 默认使用 `gemini-2.5-flash`（失败时自动回退 `gemini-2.0-flash`）。

---

## 第四步：在 iPhone 上接收提醒（二选一，或两个都用）

### 方式 A：最省事！一键订阅进 iPhone 自带「日历」（免搭快捷指令）

1. 打开 iPhone **设置 → App → 日历（或直接点日历）→ 日历账户 → 添加账户 → 其他 → 添加已订阅的日历**。
2. 在「服务器」里粘贴下面这个专属链接并点「下一步 → 存储」即可：
   ```text
   https://raw.githubusercontent.com/Saf0001/njtech-jwc-notifier/main/output/jwc.ics
   ```
3. 以后所有本科生教务待办与截止时间会自动同步到 iPhone 日历，并在前 15 分钟弹窗提醒。

---

### 方式 B：接入苹果「提醒事项」（iPhone 快捷指令）

#### 4.1 先在手机里建一个列表

打开 iPhone 自带的 **「提醒事项」** App → 右下角 **「添加列表」** → 命名为 **`教务通知`**。

### 4.2 搭建「同步教务提醒」快捷指令

把下面链接里的 `<你的GitHub用户名>` 换成你的真实用户名（可以先在 Safari 里打开确认能看到 JSON 文字）：

```text
https://raw.githubusercontent.com/<你的GitHub用户名>/njtech-jwc-notifier/main/output/latest.json
```

打开 iPhone **「快捷指令」** App → 点右上角 **`+`** 新建快捷指令，命名为 **`同步南工大教务提醒`**，按顺序添加以下积木：

1. **获取 URL 内容**
   - URL 填入上面的 `latest.json` 链接。
2. **获取词典值**
   - 键填写：`reminders`
   - 词典选择上一步的 **`URL 的内容`**。
3. **重复每一项**（输入选择上一步的 **`词典值`**）
   - 在循环内部依次添加：
   - **3.1 获取词典值**：键填 `title`，词典选 **`重复项目`**（可重命名变量为 `标题`）。
   - **3.2 获取词典值**：键填 `remind_at`，词典选 **`重复项目`**（可重命名变量为 `提醒时间`）。
   - **3.3 获取词典值**：键填 `notes`，词典选 **`重复项目`**（可重命名变量为 `备注`）。
   - **3.4 查找提醒事项**（防重复写入）：
     - 添加筛选条件 1：**`列表`** **`是`** **`教务通知`**
     - 添加筛选条件 2：**`标题`** **`包含`** **`[3.1 的标题]`**
   - **3.5 如果**：**`[3.4 的提醒事项]`** **`没有任何值`**
     - **添加新提醒事项**：
       - 提醒标题：选 **`[3.1 的标题]`**
       - 列表：选 **`教务通知`**
       - 展开更多选项 → 打开 **提醒** → 时间选 **`[3.2 的提醒时间]`**
       - 备注：选 **`[3.3 的备注]`**
   - **3.6 结束如果**
4. **结束重复**
5. *（可选，未装 Bark 时推荐）* 在循环外再加 3 步弹窗通知：
   - **获取词典值**：在 **`URL 的内容`** 中获取 `new_count`
   - **如果** `new_count`（设为数字）**`大于`** `0`：
     - **获取词典值**：在 **`URL 的内容`** 中获取 `push_body`
     - **显示通知**：内容填 `push_body`，标题填 `南工大教务早报`
   - **结束如果**

建好后先点右下角 **▶ 运行** 测试一次，确认「提醒事项 → 教务通知」里成功出现了对应待办（再运行一次应不会重复生成）。

### 4.3 设置每天早上 9:15 自动同步

打开 **「快捷指令」** App → 底部切到 **「自动化」** → 右上角 **`+`** → **`特定时间`**：

- 时间选 **`09:15`**（留出 15 分钟确保云端 9:00 左右的早报已提交完成）
- 重复选 **`每天`**
- 勾选 **`立即运行`**（关闭「运行时通知」可更安静）
- 下一步选择刚才建好的 **`同步南工大教务提醒`** → 完成！

---

## 本地离线测试命令

```bash
python notifier.py --dry-run --offline --html-file <本地保存的ggtz.htm路径>
```
