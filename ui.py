from typing import Any, Dict, List, Optional
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton
from config import BRAND_NAME, OWNER_CLEAN, OWNER_USERNAME


def plain_msg(lines: List[str]) -> str:
    return "\n".join(lines)


def owner_dm_url() -> str:
    return f"https://t.me/{OWNER_CLEAN}"


def build_plans_keyboard(plans: Dict[str, Any], selected_plan_key: str = "ultimate") -> InlineKeyboardMarkup:
    p_std = plans.get("standard", {})
    p_prm = plans.get("premium", {})
    p_max = plans.get("max", {})
    p_ult = plans.get("ultimate", {})

    b_std = InlineKeyboardButton(
        f"{p_std.get('title', 'Standard Plan')} ({p_std.get('price_label', '₹29')})",
        callback_data="plan_select:standard",
    )
    b_prm = InlineKeyboardButton(
        f"{p_prm.get('title', 'Premium Plan')} ({p_prm.get('price_label', '₹99')})",
        callback_data="plan_select:premium",
    )
    b_max = InlineKeyboardButton(
        f"{p_max.get('title', 'Max Plan')} ({p_max.get('price_label', '₹199')})",
        callback_data="plan_select:max",
    )
    b_ult = InlineKeyboardButton(
        f"{p_ult.get('title', 'Ultimate Plan')}",
        callback_data="plan_select:ultimate",
    )

    b_redeem = InlineKeyboardButton("Redeem Code", callback_data="redeem_prompt")
    b_owner = InlineKeyboardButton(
        f"Owner ({OWNER_USERNAME})",
        url=owner_dm_url(),
    )

    return InlineKeyboardMarkup([
        [b_std, b_prm],
        [b_max, b_ult],
        [b_redeem],
        [b_owner],
    ])


def build_send_to_admin_keyboard(plan_key: str, days: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Send to Admin", callback_data=f"send_admin:{plan_key}:{days}")],
        [InlineKeyboardButton(f"Chat with {OWNER_USERNAME}", url=owner_dm_url())],
        [InlineKeyboardButton("Redeem Code", callback_data="redeem_prompt")],
    ])


def build_quiz_created_keyboard(quiz_id: str, bot_username: str = "") -> InlineKeyboardMarkup:
    clean_bot = (bot_username or "").lstrip("@")
    start_url = f"https://t.me/{clean_bot}?start={quiz_id}" if clean_bot else None
    rows = []
    if start_url:
        rows.append([InlineKeyboardButton("Start Quiz", url=start_url)])
        rows.append([InlineKeyboardButton("Add to Group", url=f"https://t.me/{clean_bot}?startgroup={quiz_id}")])
    rows.append([InlineKeyboardButton("Share", switch_inline_query=quiz_id)])
    rows.append([
        InlineKeyboardButton("Play (Practice)", callback_data=f"play_init:{quiz_id}:practice"),
        InlineKeyboardButton("Play (Exam)", callback_data=f"play_init:{quiz_id}:exam"),
    ])
    return InlineKeyboardMarkup(rows)


def build_shuffle_keyboard(quiz_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Questions", callback_data=f"cfg_shuf:{quiz_id}:questions"),
            InlineKeyboardButton("Options", callback_data=f"cfg_shuf:{quiz_id}:options"),
            InlineKeyboardButton("Both", callback_data=f"cfg_shuf:{quiz_id}:both"),
        ],
        [InlineKeyboardButton("No Shuffle", callback_data=f"cfg_shuf:{quiz_id}:none")],
    ])


def build_timer_keyboard(quiz_id: str, default_sec: int = 20) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("10s", callback_data=f"cfg_tmr:{quiz_id}:10"),
            InlineKeyboardButton("15s", callback_data=f"cfg_tmr:{quiz_id}:15"),
            InlineKeyboardButton("20s", callback_data=f"cfg_tmr:{quiz_id}:20"),
        ],
        [
            InlineKeyboardButton("25s", callback_data=f"cfg_tmr:{quiz_id}:25"),
            InlineKeyboardButton("30s", callback_data=f"cfg_tmr:{quiz_id}:30"),
            InlineKeyboardButton("40s", callback_data=f"cfg_tmr:{quiz_id}:40"),
        ],
        [InlineKeyboardButton(f"Quiz default ({default_sec}s)", callback_data=f"cfg_tmr:{quiz_id}:{default_sec}")],
    ])


def build_neg_keyboard(quiz_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("1/4", callback_data=f"cfg_neg:{quiz_id}:0.25"),
            InlineKeyboardButton("1/3", callback_data=f"cfg_neg:{quiz_id}:0.333"),
            InlineKeyboardButton("1/2", callback_data=f"cfg_neg:{quiz_id}:0.5"),
            InlineKeyboardButton("1", callback_data=f"cfg_neg:{quiz_id}:1.0"),
        ],
        [InlineKeyboardButton("Skip (no negative)", callback_data=f"cfg_neg:{quiz_id}:0.0")],
    ])


def build_anticheat_keyboard(quiz_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Yes, Enable Anti-Cheat", callback_data=f"cfg_ac:{quiz_id}:1"),
            InlineKeyboardButton("No, Skip", callback_data=f"cfg_ac:{quiz_id}:0"),
        ]
    ])


def build_exp_keyboard(quiz_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Yes, show explanation", callback_data=f"cfg_exp:{quiz_id}:1"),
            InlineKeyboardButton("No (default)", callback_data=f"cfg_exp:{quiz_id}:0"),
        ]
    ])


def build_pos_mark_keyboard(quiz_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("1", callback_data=f"cfg_pos:{quiz_id}:1"),
            InlineKeyboardButton("2", callback_data=f"cfg_pos:{quiz_id}:2"),
            InlineKeyboardButton("3", callback_data=f"cfg_pos:{quiz_id}:3"),
            InlineKeyboardButton("4", callback_data=f"cfg_pos:{quiz_id}:4"),
            InlineKeyboardButton("5", callback_data=f"cfg_pos:{quiz_id}:5"),
        ],
        [InlineKeyboardButton("Skip (default 1)", callback_data=f"cfg_pos:{quiz_id}:1")],
        [InlineKeyboardButton("Quick Start (all defaults)", callback_data=f"cfg_quick:{quiz_id}")],
    ])


def build_ready_start_keyboard(quiz_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Start Quiz", callback_data=f"cfg_launch:{quiz_id}")]
    ])


def build_owner_main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Owner & Admin", callback_data="menu:owner_admin"),
            InlineKeyboardButton("Force Join & Storage", callback_data="menu:force_storage"),
        ],
        [
            InlineKeyboardButton("Plans & Redeem", callback_data="menu:plans_redeem"),
            InlineKeyboardButton("Ban & Search Users", callback_data="menu:ban_search"),
        ],
        [
            InlineKeyboardButton("Quiz, HTML & PDF", callback_data="menu:quiz_media"),
            InlineKeyboardButton("Live Quiz & Modes", callback_data="menu:live_modes"),
        ],
    ])


def build_owner_submenu(section: str) -> InlineKeyboardMarkup:
    if section == "owner_admin":
        rows = [
            [
                InlineKeyboardButton("Add Admin", callback_data="cmd_hint:/addadmin"),
                InlineKeyboardButton("Rem Admin", callback_data="cmd_hint:/remadmin"),
                InlineKeyboardButton("Admin Rights", callback_data="cmd_hint:/adminrights"),
            ],
            [
                InlineKeyboardButton("Permissions", callback_data="cmd_hint:/permissions"),
                InlineKeyboardButton("Broadcast", callback_data="cmd_hint:/broadcast"),
                InlineKeyboardButton("Maintenance", callback_data="toggle:maintenance"),
            ],
            [
                InlineKeyboardButton("Sleep Mode", callback_data="toggle:sleep"),
                InlineKeyboardButton("Wake Up", callback_data="toggle:wake"),
                InlineKeyboardButton("Back", callback_data="menu:home"),
            ],
        ]
    elif section == "force_storage":
        rows = [
            [
                InlineKeyboardButton("Set Force Join", callback_data="cmd_hint:/setforcejoin"),
                InlineKeyboardButton("Rem Force Join", callback_data="cmd_hint:/remforcejoin"),
                InlineKeyboardButton("List Force Join", callback_data="quick:/listforcejoin"),
            ],
            [
                InlineKeyboardButton("Set Storage", callback_data="cmd_hint:/setstorage"),
                InlineKeyboardButton("Get Quiz File", callback_data="cmd_hint:/getfile"),
                InlineKeyboardButton("Backup", callback_data="quick:/backup"),
            ],
            [
                InlineKeyboardButton("Logs", callback_data="quick:/logs"),
                InlineKeyboardButton("Live Log", callback_data="quick:/livelog"),
                InlineKeyboardButton("Back", callback_data="menu:home"),
            ],
        ]
    elif section == "plans_redeem":
        rows = [
            [
                InlineKeyboardButton("Plans", callback_data="quick:/plans"),
                InlineKeyboardButton("Add Plan", callback_data="cmd_hint:/addplan"),
                InlineKeyboardButton("Edit Plan", callback_data="cmd_hint:/editplan"),
            ],
            [
                InlineKeyboardButton("Del Plan", callback_data="cmd_hint:/delplan"),
                InlineKeyboardButton("Gen Redeem", callback_data="cmd_hint:/genredeem"),
                InlineKeyboardButton("Grant Plan", callback_data="cmd_hint:/grantplan"),
            ],
            [
                InlineKeyboardButton("Revoke Plan", callback_data="cmd_hint:/revokeplan"),
                InlineKeyboardButton("Plan Users", callback_data="quick:/planusers"),
                InlineKeyboardButton("Back", callback_data="menu:home"),
            ],
        ]
    elif section == "ban_search":
        rows = [
            [
                InlineKeyboardButton("Search by User ID", callback_data="quick:/finduser"),
                InlineKeyboardButton("Ban Manager", callback_data="quick:/banmanager"),
                InlineKeyboardButton("Ban User", callback_data="cmd_hint:/banuser"),
            ],
            [
                InlineKeyboardButton("Banned Users", callback_data="quick:/bannedusers"),
                InlineKeyboardButton("Unban User", callback_data="quick:/unbanuser"),
                InlineKeyboardButton("Back", callback_data="menu:home"),
            ],
        ]
    elif section == "quiz_media":
        rows = [
            [
                InlineKeyboardButton("Create Quiz", callback_data="quick:/create"),
                InlineKeyboardButton("Done", callback_data="quick:/done"),
                InlineKeyboardButton("Cancel", callback_data="quick:/cancel"),
            ],
            [
                InlineKeyboardButton("My Quizzes", callback_data="quick:/myquizzes"),
                InlineKeyboardButton("Import Quiz", callback_data="cmd_hint:/import"),
                InlineKeyboardButton("Duplicate", callback_data="cmd_hint:/duplicate"),
            ],
            [
                InlineKeyboardButton("Set Expiry", callback_data="cmd_hint:/expiry"),
                InlineKeyboardButton("HTML Report", callback_data="quick:/html"),
                InlineKeyboardButton("Back", callback_data="menu:home"),
            ],
        ]
    else:
        rows = [
            [
                InlineKeyboardButton("Fast", callback_data="quick:/fast"),
                InlineKeyboardButton("Slow", callback_data="quick:/slow"),
                InlineKeyboardButton("Normal", callback_data="quick:/normal"),
            ],
            [
                InlineKeyboardButton("Pause", callback_data="quick:/pause"),
                InlineKeyboardButton("Resume", callback_data="quick:/resume"),
                InlineKeyboardButton("Stop Quiz", callback_data="quick:/stop"),
            ],
            [
                InlineKeyboardButton("PDF Series", callback_data="cmd_hint:/testseries"),
                InlineKeyboardButton("Clean & Restart", callback_data="toggle:cleanup_restart"),
                InlineKeyboardButton("Back", callback_data="menu:home"),
            ],
        ]
    return InlineKeyboardMarkup(rows)


def build_category_reply_keyboard(category: str = "home") -> ReplyKeyboardMarkup:
    cat = (category or "home").lower()
    if cat == "owner_panel":
        grid = [
            [KeyboardButton("Add Admin"), KeyboardButton("Rem Admin"), KeyboardButton("Admin Rights")],
            [KeyboardButton("Permissions"), KeyboardButton("Broadcast"), KeyboardButton("Maintenance")],
            [KeyboardButton("Sleep Mode"), KeyboardButton("Wake Up"), KeyboardButton("Main Menu")],
        ]
    elif cat == "plans_panel":
        grid = [
            [KeyboardButton("Plans"), KeyboardButton("Add Plan"), KeyboardButton("Gen Redeem")],
            [KeyboardButton("Grant Plan"), KeyboardButton("Revoke Plan"), KeyboardButton("Plan Users")],
            [KeyboardButton("Find User"), KeyboardButton("Ban Manager"), KeyboardButton("Main Menu")],
        ]
    elif cat == "quiz_panel":
        grid = [
            [KeyboardButton("Create Quiz"), KeyboardButton("Done"), KeyboardButton("Cancel")],
            [KeyboardButton("My Quizzes"), KeyboardButton("Import Quiz"), KeyboardButton("Duplicate Quiz")],
            [KeyboardButton("Set Expiry"), KeyboardButton("HTML Report"), KeyboardButton("Main Menu")],
        ]
    elif cat == "live_panel":
        grid = [
            [KeyboardButton("Fast"), KeyboardButton("Slow"), KeyboardButton("Normal")],
            [KeyboardButton("Pause"), KeyboardButton("Resume"), KeyboardButton("Stop Quiz")],
            [KeyboardButton("PDF Series"), KeyboardButton("Set Storage"), KeyboardButton("Main Menu")],
        ]
    elif cat == "system_panel":
        grid = [
            [KeyboardButton("Set Force Join"), KeyboardButton("List Force Join"), KeyboardButton("Rem Force Join")],
            [KeyboardButton("Get Quiz File"), KeyboardButton("Logs"), KeyboardButton("Live Log")],
            [KeyboardButton("Backup"), KeyboardButton("Clean & Restart"), KeyboardButton("Main Menu")],
        ]
    else:
        grid = [
            [KeyboardButton("Owner Panel"), KeyboardButton("Plans Panel"), KeyboardButton("Quiz Panel")],
            [KeyboardButton("Live Panel"), KeyboardButton("System Panel"), KeyboardButton("My Quizzes")],
        ]
    return ReplyKeyboardMarkup(grid, resize_keyboard=True, is_persistent=False)
