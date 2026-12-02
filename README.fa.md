# Sayback — پلیر صوتی هوشمند و دسترس‌پذیر برای ایجنت‌های کدنویسی

> **[English Documentation (مستندات انگلیسی)](README.md)**

**Sayback** یک سرور **MCP**، کنترلر خط فرمان و افزونهٔ گرافیکی برای **VS Code / Cursor** است که پاسخ‌های طولانی ایجنت‌های کدنویسی (**Claude Code، Cursor، Kilo Code، Cline، Roo Code، OpenCode**) را هوشمندانه، بندبه‌بند و بدون خواندن بلوک‌های شلوغ کد برایتان می‌خواند (نسخهٔ آلفا `v0.1.0`).

این ابزار مخصوص برنامه‌نویسانی ساخته شده که با **خستگی چشم، کم‌بینایی یا حساسیت به نور مانیتور** سر و کار دارند و می‌خواهند بدون نیاز به GPU یا کلید API پولی، پاسخ‌های ۲۰ تا ۲۰۰ خطی ایجنت‌ها را مانند یک پادکست قابل‌کنترل بشنوند.

---

## امکانات کلیدی

- **پخش بندبه‌بند با حافظهٔ پایدار (`state.json`):** پاسخ‌های طولانی را به بندهای ۱ تا ۲ جمله‌ای می‌شکند، بندهای بعدی را از قبل آماده می‌کند تا مکث بین جملات به حداقل برسد، و موقعیت دقیق شما را روی دیسک ذخیره می‌کند؛ حتی ساعت‌ها بعد با دستور `sayback resume` از ابتدای همان بند ذخیره شده ادامه می‌دهد.
- **فیلتر هوشمند کد (Code-Aware Sanitizer):** بلوک‌های کد (از جمله ۴بک‌تیکی و بسته‌نشده)، بدنهٔ `git diff`، کدهای رنگی ANSI ترمینال و لینک‌های طولانی را حذف می‌کند، اما نام فایل‌ها، توابع و ژنریک‌هایی مثل `Vec<u8>` را تمیز نگه می‌دارد.
- **تشخیص خودکار ۱۲ زبان با قانون زبان لنگر (Anchor Language):** پشتیبانی از فارسی، انگلیسی، عربی، ترکی، آلمانی، فرانسوی، اسپانیایی، روسی، چینی، ژاپنی، کره‌ای و هندی با تفکیک فارسی از عربی، بندبندی متن‌های CJK بدون فاصله، و حفظ زبان/گویندهٔ مستقل هر پیام در صف چندزبانه (`enqueue`).
- **دیمن تک‌نمونه‌ای امن با خاموشی خودکار:** فقط روی `127.0.0.1` با توکن تصادفی اجرا می‌شود، درخواست‌های هم‌زمان را قفل‌گذاری می‌کند و در زمان بیکاری خودکار خاموش می‌شود.
- **افزونهٔ گرافیکی VS Code / Cursor و کنترلر زندهٔ ترمینال (`sayback controller`):** نوار وضعیت خلوت در پایین سمت راست، پنل گرافیکی در **Bottom Panel** (کنار Terminal) با بزرگ‌نمایی `S / M / L / XL`، برچسب‌های صفحه‌خوان (ARIA / `accessibilityInformation`)، نمایش خطاها و پشتیبانی خودکار راست‌به‌چپ (`dir="auto"`).

---

## حریم خصوصی و رفتار آفلاین

پیش از استفاده در پروژه‌های حساس به این موارد توجه کنید:

- **سرویس آنلاین `edge-tts`:** به‌صورت پیش‌فرض، متن **پاک‌سازی‌شده** (بدون بلوک‌های کد و diff) برای تبدیل به صوت عصبی به سرویس آنلاین Microsoft Edge TTS ارسال می‌شود (بدون نیاز به کلید API و بدون هیچ تلمتری از سمت Sayback).
- **فیلتر کد جایگزین سانسور Secret نیست:** Sanitizer برای خوانش راحت ساخته شده، نه پاک‌کردن رمزها و توکن‌ها؛ فایل‌های `.env` یا کلیدهای محرمانه را به آن نسپارید.
- **رفتار آفلاین و Circuit Breaker:** در قطعی اینترنت، Sayback پس از خطای شبکه برای ۶۰ ثانیه مستقیم به موتور آفلاین سیستم‌عامل سوئیچ می‌کند (با متغیر `SAYBACK_TTS_ENGINE=system` می‌توانید همیشه آفلاین کار کنید):
  - **مک (macOS):** دستور داخلی `say` (توجه: مک به‌طور پیش‌فرض صدای آفلاین فارسی/عربی/CJK ندارد).
  - **ویندوز:** موتور داخلی `System.Speech` با ورودی امن UTF-8.
  - **لینوکس:** `espeak-ng` یا `espeak` (در صورت نصب).
- **ذخیره‌سازی امن و پاک‌سازی فوری:** فایل وضعیت (`state.json`) و کش صدا با مجوز خصوصی (`0700`/`0600` در POSIX) ذخیره می‌شوند و تاریخچهٔ پیام‌های قبلی نگه داشته نمی‌شود. هر زمان خواستید با `sayback clear` کل وضعیت و فایل‌های صوتی کش را فوری پاک کنید.

---

## نصب سریع

### ۱. نصب هستهٔ پایتون (CLI + سرور MCP)

```bash
# روش پیشنهادی با pipx از PyPI
pipx install sayback

# یا با uv
uv tool install sayback

# یا با pip داخل محیط مجازی
pip install sayback

# یا نصب مستقیم آخرین نسخه از GitHub
pipx install "git+https://github.com/ELLPAA/sayback.git"
```

> **پیش‌نیاز صدا در لینوکس:** حداقل یکی از پلیرهای `mpv`، `ffplay` (پکیج `ffmpeg`) یا `mpg123` را نصب کنید.

تست سلامت و پخش زنده:

```bash
sayback doctor --live
sayback say "سلام! موتور صوتی سی‌بک با موفقیت آماده به کار شد."
```

### ۲. نصب افزونهٔ VS Code / Cursor

فایل `sayback-player-0.1.0.vsix` را از بخش [Releases](https://github.com/ELLPAA/sayback/releases) دانلود کنید (یا با `python scripts/build_vsix.py` بسازید) و نصب کنید:

```bash
code --install-extension sayback-player-0.1.0.vsix
# یا برای Cursor:
cursor --install-extension sayback-player-0.1.0.vsix
```

سپس در ادیتور دستور `Developer: Reload Window` را اجرا کنید.

---

## اتصال به ایجنت‌های کدنویسی

> **نکتهٔ مهم برای ادیتورهای گرافیکی (macOS / Windows):** اگر ادیتور با خطای پیدا نشدن `sayback` مواجه شد، دستور `which sayback` (مک/لینوکس) یا `where sayback` (ویندوز) را در ترمینال بزنید و **مسیر کامل (Absolute Path)** را در تنظیمات MCP قرار دهید.

### Claude Code (سرور MCP یا Stop Hook خودکار)

```bash
claude mcp add sayback -- sayback mcp
```

یا برای خواندن خودکار پایان هر پاسخ در `~/.claude/settings.json`:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "sayback hook"
          }
        ]
      }
    ]
  }
}
```

### Kilo Code / OpenCode (`kilo.jsonc` / `opencode.json`)

```json
{
  "mcp": {
    "sayback": {
      "type": "local",
      "command": ["sayback", "mcp"],
      "enabled": true
    }
  }
}
```

### Cursor / Cline / Roo Code (`mcp.json`)

```json
{
  "mcpServers": {
    "sayback": {
      "command": "sayback",
      "args": ["mcp"]
    }
  }
}
```

### قانون یک‌خطی (Global Rule) برای خوانش خودکار در کلاینت‌های MCP

در کلاینت‌هایی مثل **Cursor، Kilo Code، Cline، Roo Code و OpenCode** برای اینکه ایجنت بعد از پاسخ‌های توضیحی خودش ابزار `speak` را صدا بزند، این یک خط را در Custom/Global Instructions اضافه کنید:

```text
After answering an explanation or analysis question, call the `sayback` MCP `speak` tool once with your plain-language explanation (or a concise `spoken_summary`) so I can listen hands-free.
```

---

## کنترلر زندهٔ ترمینال و دستورات پرکاربرد

```bash
sayback controller               # کنترلر کیبوردی ترمینال (Space, ←/→, r, c, s, +/-, q)
sayback prefs --voice farid      # قفل روی صدای فارسی فرید (یا auto برای تشخیص خودکار)
sayback prefs --rate +10%        # تنظیم سرعت خوانش
sayback clear                    # پاک‌سازی فوری state.json و کش صوتی
sayback doctor --live            # بررسی سلامت و تست زندهٔ سنتز صدا
```

---

## وضعیت پشتیبانی پلتفرم‌ها (v0.1.0 Alpha)

| سیستم‌عامل | پخش صدا | موتور آفلاین | وضعیت تست |
| :--- | :--- | :--- | :--- |
| **macOS** | `afplay` داخلی | `say` داخلی (زبان‌های لاتین/نصب‌شده) | تست زنده روی مک + CI |
| **Linux** | `mpv` / `ffplay` / `mpg123` / `cvlc` و `paplay` | `espeak-ng` / `espeak` | ماتریس CI خودکار (Python 3.10–3.13) |
| **Windows** | `winmm` MCI داخلی | `System.Speech` داخلی | ماتریس CI خودکار (Python 3.10–3.13) |

---

## مجوز انتشار

این پروژه تحت مجوز **MIT** منتشر شده است ([LICENSE](LICENSE)).
