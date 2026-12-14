from typing import Any, Dict, List, Optional
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton
from config import BRAND_NAME, OWNER_USERNAME


def designer_box(header: str, lines: List[str], footer: Optional[str] = None) -> str:
    foot = footer or f"✦ {BRAND_NAME} • {OWNER_USERNAME}"
    body = "\n".join(lines)
    return (
        f"╔══════════════════════════╗\n"
        f"   {header}\n"
        f"╚══════════════════════════╝\n"
        f"{body}\n"
        f"──────────────────────────\n"
        f"{foot}"
    )


def build_plans_keyboard(plans: Dict[str, Any], selected_plan_key: str = "ultimate") -> InlineKeyboardMarkup:
    p_std = plans.get("standard", {})
    p_prm = plans.get("premium", {})
    p_max = plans.get("max", {})
    p_ult = plans.get("ultimate", {})

    b_std = InlineKeyboardButton(
        f"💎 {p_std.get('title', 'Standard Plan')} ({p_std.get('price_label', '₹29')})",
        callback_data="plan_select:standard",
    )
    b_prm = InlineKeyboardButton(
        f"⭐ {p_prm.get('title', 'Premium Plan')} ({p_prm.get('price_label', '₹99')})",
        callback_data="plan_select:premium",
    )
    b_max = InlineKeyboardButton(
        f"🚀 {p_max.get('title', 'Max Plan')} ({p_max.get('price_label', '₹199')})",
        callback_data="plan_select:max",
    )
    b_ult = InlineKeyboardButton(
        f"👑 {p_ult.get('title', 'Ultimate Plan')}",
        callback_data="plan_select:ultimate",
    )

    b_redeem = InlineKeyboardButton("🎟️ Redeem Code", callback_data="redeem_prompt")
    b_owner = InlineKeyboardButton(
        f"👤 Owner ({OWNER_USERNAME})",
        callback_data=f"owner_prefill:{selected_plan_key}",
    )

    return InlineKeyboardMarkup([
        [b_std, b_prm],
        [b_max, b_ult],
        [b_redeem],
        [b_owner],
    ])


def build_send_to_admin_keyboard(plan_key: str, days: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 Send to Admin", callback_data=f"send_admin:{plan_key}:{days}")],
        [InlineKeyboardButton("🎟️ Redeem Code", callback_data="redeem_prompt")],
        [InlineKeyboardButton(f"👤 Owner ({OWNER_USERNAME})", callback_data=f"owner_prefill:{plan_key}")],
    ])


def build_owner_main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👑 Owner & Admin", callback_data="menu:owner_admin"),
            InlineKeyboardButton("📢 Force Join & Storage", callback_data="menu:force_storage"),
        ],
        [
            InlineKeyboardButton("💎 Plans & Redeem", callback_data="menu:plans_redeem"),
            InlineKeyboardButton("🔨 Ban & Search Users", callback_data="menu:ban_search"),
        ],
        [
            InlineKeyboardButton("📝 Quiz, HTML & PDF", callback_data="menu:quiz_media"),
            InlineKeyboardButton("⚡ Live Quiz & Modes", callback_data="menu:live_modes"),
        ],
    ])


def build_owner_submenu(section: str) -> InlineKeyboardMarkup:
    if section == "owner_admin":
        rows = [
            [
                InlineKeyboardButton("➕ Add Admin", callback_data="cmd_hint:/addadmin"),
                InlineKeyboardButton("➖ Rem Admin", callback_data="cmd_hint:/remadmin"),
                InlineKeyboardButton("🛡️ Admin Rights", callback_data="cmd_hint:/adminrights"),
            ],
            [
                InlineKeyboardButton("🔐 Permissions", callback_data="cmd_hint:/permissions"),
                InlineKeyboardButton("📣 Broadcast", callback_data="cmd_hint:/broadcast"),
                InlineKeyboardButton("🛠️ Maintenance", callback_data="toggle:maintenance"),
            ],
            [
                InlineKeyboardButton("😴 Sleep Mode", callback_data="toggle:sleep"),
                InlineKeyboardButton("⏰ Wake Up", callback_data="toggle:wake"),
                InlineKeyboardButton("⬅️ Back", callback_data="menu:home"),
            ],
        ]
    elif section == "force_storage":
        rows = [
            [
                InlineKeyboardButton("📢 Set Force Join", callback_data="cmd_hint:/setforcejoin"),
                InlineKeyboardButton("❌ Rem Force Join", callback_data="cmd_hint:/remforcejoin"),
                InlineKeyboardButton("📋 List Force Join", callback_data="quick:/listforcejoin"),
            ],
            [
                InlineKeyboardButton("🗄️ Set Storage", callback_data="cmd_hint:/setstorage"),
                InlineKeyboardButton("📦 Get Quiz File", callback_data="cmd_hint:/getfile"),
                InlineKeyboardButton("💾 Backup", callback_data="quick:/backup"),
            ],
            [
                InlineKeyboardButton("📜 Logs", callback_data="quick:/logs"),
                InlineKeyboardButton("📡 Live Log", callback_data="quick:/livelog"),
                InlineKeyboardButton("⬅️ Back", callback_data="menu:home"),
            ],
        ]
    elif section == "plans_redeem":
        rows = [
            [
                InlineKeyboardButton("💎 Plans (2x2)", callback_data="quick:/plans"),
                InlineKeyboardButton("➕ Add Plan", callback_data="cmd_hint:/addplan"),
                InlineKeyboardButton("✏️ Edit Plan", callback_data="cmd_hint:/editplan"),
            ],
            [
                InlineKeyboardButton("🗑️ Del Plan", callback_data="cmd_hint:/delplan"),
                InlineKeyboardButton("🎟️ Gen Redeem", callback_data="cmd_hint:/genredeem"),
                InlineKeyboardButton("🎁 Grant Plan", callback_data="cmd_hint:/grantplan"),
            ],
            [
                InlineKeyboardButton("🚫 Revoke Plan", callback_data="cmd_hint:/revokeplan"),
                InlineKeyboardButton("👥 Plan Users", callback_data="quick:/planusers"),
                InlineKeyboardButton("⬅️ Back", callback_data="menu:home"),
            ],
        ]
    elif section == "ban_search":
        rows = [
            [
                InlineKeyboardButton("🔍 Search by User ID", callback_data="quick:/finduser"),
                InlineKeyboardButton("🔨 Ban Manager", callback_data="quick:/banmanager"),
                InlineKeyboardButton("🚫 Ban User", callback_data="cmd_hint:/banuser"),
            ],
            [
                InlineKeyboardButton("📋 Banned Users", callback_data="quick:/bannedusers"),
                InlineKeyboardButton("🔓 Unban User", callback_data="quick:/unbanuser"),
                InlineKeyboardButton("⬅️ Back", callback_data="menu:home"),
            ],
        ]
    elif section == "quiz_media":
        rows = [
            [
                InlineKeyboardButton("📝 Create Quiz", callback_data="quick:/create"),
                InlineKeyboardButton("✅ Done", callback_data="quick:/done"),
                InlineKeyboardButton("❌ Cancel", callback_data="quick:/cancel"),
            ],
            [
                InlineKeyboardButton("📚 My Quizzes", callback_data="quick:/myquizzes"),
                InlineKeyboardButton("📥 Import Quiz", callback_data="cmd_hint:/import"),
                InlineKeyboardButton("📄 Duplicate", callback_data="cmd_hint:/duplicate"),
            ],
            [
                InlineKeyboardButton("⏳ Set Expiry", callback_data="cmd_hint:/expiry"),
                InlineKeyboardButton("🌐 HTML Report", callback_data="quick:/html"),
                InlineKeyboardButton("⬅️ Back", callback_data="menu:home"),
            ],
        ]
    else:
        rows = [
            [
                InlineKeyboardButton("⚡ Fast", callback_data="quick:/fast"),
                InlineKeyboardButton("🐢 Slow", callback_data="quick:/slow"),
                InlineKeyboardButton("🔵 Normal", callback_data="quick:/normal"),
            ],
            [
                InlineKeyboardButton("⏸️ Pause", callback_data="quick:/pause"),
                InlineKeyboardButton("▶️ Resume", callback_data="quick:/resume"),
                InlineKeyboardButton("🛑 Stop Quiz", callback_data="quick:/stop"),
            ],
            [
                InlineKeyboardButton("📄 PDF Series", callback_data="cmd_hint:/testseries"),
                InlineKeyboardButton("🧹 Cleanup/Restart", callback_data="toggle:cleanup_restart"),
                InlineKeyboardButton("⬅️ Back", callback_data="menu:home"),
            ],
        ]
    return InlineKeyboardMarkup(rows)


def build_owner_3x3_reply_keyboard(page: int = 1) -> ReplyKeyboardMarkup:
    p = max(1, min(5, int(page)))
    if p == 1:
        grid = [
            [KeyboardButton("👑 Owner Panel"), KeyboardButton("➕ Add Admin"), KeyboardButton("➖ Rem Admin")],
            [KeyboardButton("🛡️ Admin Rights"), KeyboardButton("🔐 Permissions"), KeyboardButton("📢 Set Force Join")],
            [KeyboardButton("📋 List Force Join"), KeyboardButton("❌ Rem Force Join"), KeyboardButton("➡️ Next Page")],
        ]
    elif p == 2:
        grid = [
            [KeyboardButton("💎 Plans (2x2)"), KeyboardButton("➕ Add Plan"), KeyboardButton("✏️ Edit Plan")],
            [KeyboardButton("🗑️ Del Plan"), KeyboardButton("🎟️ Gen Redeem"), KeyboardButton("🎁 Grant Plan")],
            [KeyboardButton("🚫 Revoke Plan"), KeyboardButton("⬅️ Prev Page"), KeyboardButton("➡️ Next Page")],
        ]
    elif p == 3:
        grid = [
            [KeyboardButton("🗄️ Set Storage"), KeyboardButton("📦 Get Quiz File"), KeyboardButton("📥 Import Quiz")],
            [KeyboardButton("📄 Duplicate Quiz"), KeyboardButton("⏳ Set Expiry"), KeyboardButton("📝 Create Quiz")],
            [KeyboardButton("📚 My Quizzes"), KeyboardButton("⬅️ Prev Page"), KeyboardButton("➡️ Next Page")],
        ]
    elif p == 4:
        grid = [
            [KeyboardButton("⚡ Fast"), KeyboardButton("🐢 Slow"), KeyboardButton("🔵 Normal")],
            [KeyboardButton("⏸️ Pause"), KeyboardButton("▶️ Resume"), KeyboardButton("🛑 Stop Quiz")],
            [KeyboardButton("🌐 HTML Report"), KeyboardButton("📄 PDF Series"), KeyboardButton("➡️ Next Page")],
        ]
    else:
        grid = [
            [KeyboardButton("📣 Broadcast"), KeyboardButton("🛠️ Maintenance"), KeyboardButton("😴 Sleep Mode")],
            [KeyboardButton("⏰ Wake Up"), KeyboardButton("📜 Logs"), KeyboardButton("📡 Live Log")],
            [KeyboardButton("💾 Backup"), KeyboardButton("🧹 Clean & Restart"), KeyboardButton("⬅️ Prev Page")],
        ]
    return ReplyKeyboardMarkup(grid, resize_keyboard=True, is_persistent=False)
