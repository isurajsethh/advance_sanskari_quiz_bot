import asyncio
import json
import random
import string
import time
from typing import Any, Dict, List, Optional

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Poll,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PollAnswerHandler,
    filters,
)

from config import BOT_TOKEN, BRAND_NAME, OWNER_CLEAN, OWNER_ID, OWNER_USERNAME, TEMP_DIR
from exporters import build_html_quiz_file, build_pdf_test_series
from logger_and_health import (
    cleanup_temp_dir,
    get_logs,
    record_log,
    start_health_server,
    trigger_clean_restart,
)
from parsers import parse_polls_to_txt, parse_quiz_text
from storage import (
    ALL_ADMIN_RIGHTS,
    format_duration,
    format_timestamp,
    generate_plan_user_id,
    generate_quiz_id,
    get_active_plan,
    has_admin_right,
    has_bot_access,
    is_admin,
    is_owner,
    mutate_state,
    read_state,
    resolve_user_by_any_id,
)
from ui import (
    build_anticheat_keyboard,
    build_category_reply_keyboard,
    build_exp_keyboard,
    build_neg_keyboard,
    build_owner_main_menu,
    build_owner_submenu,
    build_plans_keyboard,
    build_pos_mark_keyboard,
    build_quiz_created_keyboard,
    build_ready_start_keyboard,
    build_send_to_admin_keyboard,
    build_shuffle_keyboard,
    build_timer_keyboard,
    owner_dm_url,
    plain_msg,
)


def _display_name(user) -> str:
    if not user:
        return "User"
    full = f"{user.first_name or ''} {user.last_name or ''}".strip()
    return full or (f"@{user.username}" if user.username else f"User_{user.id}")


def _display_username(user) -> str:
    if not user or not user.username:
        return "None"
    return f"@{user.username}"


def _build_payment_redirect_text(user, plan_title: str, days: int, price_label: str = "Custom") -> str:
    return plain_msg([
        f"Namaste {OWNER_USERNAME},",
        f"Name: {_display_name(user)}",
        f"Username: {_display_username(user)}",
        f"Numerical ID: {user.id}",
        f"Plan: {plan_title}",
        f"Duration: {days} days ({price_label})",
        f"Brand: {BRAND_NAME}",
        "Please share payment QR / details.",
    ])


async def _register_user(user) -> None:
    if not user:
        return
    now = int(time.time())
    name = _display_name(user)
    uname = _display_username(user)

    def _op(state: Dict[str, Any]) -> None:
        known = state.setdefault("known_users", {})
        uid_s = str(user.id)
        if uid_s not in known:
            known[uid_s] = {
                "user_id": int(user.id),
                "name": name,
                "username": uname,
                "first_seen": now,
                "last_seen": now,
            }
        else:
            known[uid_s]["name"] = name
            known[uid_s]["username"] = uname
            known[uid_s]["last_seen"] = now

    await mutate_state(_op)


async def _check_banned(update: Update) -> bool:
    user = update.effective_user
    if not user:
        return False
    state = await read_state()
    if str(user.id) in state.get("banned_users", {}):
        msg = plain_msg(["Owner ne aapko ban kar diya hai."])
        if update.callback_query:
            await update.callback_query.answer("Owner ne aapko ban kar diya hai.", show_alert=True)
        if update.effective_message:
            await update.effective_message.reply_text(msg)
        return True
    return False


async def _check_force_join(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    if not user or is_owner(user.id):
        return True
    state = await read_state()
    if is_admin(state, user.id):
        return True
    chats = state.get("force_join_chats", [])
    if not chats:
        return True

    missing: List[str] = []
    for ch in chats:
        try:
            chat_id_arg: Any = int(ch) if ch.lstrip("-").isdigit() else ch
            member = await context.bot.get_chat_member(chat_id=chat_id_arg, user_id=user.id)
            if member.status in ("left", "kicked"):
                missing.append(ch)
        except Exception:
            missing.append(ch)

    if not missing:
        return True

    buttons = []
    for ch in missing:
        clean = ch.lstrip("@")
        url = f"https://t.me/{clean}" if not ch.startswith("-100") else None
        if url:
            buttons.append([InlineKeyboardButton(f"Join {ch}", url=url)])
    buttons.append([InlineKeyboardButton("Joined - Verify", callback_data="verify_force_join")])

    msg = plain_msg([
        "Aage badhne ke liye channel/group join karein:",
        *missing,
    ])
    if update.callback_query:
        await update.callback_query.answer("Pehle channel/group join karein.", show_alert=True)
    if update.effective_message:
        await update.effective_message.reply_text(msg, reply_markup=InlineKeyboardMarkup(buttons))
    return False


async def _send_premium_gate(update: Update, plan_key: str = "ultimate") -> None:
    state = await read_state()
    plans = state.get("plans", {})
    msg = plain_msg([
        "Premium access required.",
        f"Owner: {OWNER_USERNAME}",
        "Select a plan below:",
    ])
    kb = build_plans_keyboard(plans, selected_plan_key=plan_key)
    if update.callback_query and update.callback_query.message:
        await update.callback_query.message.reply_text(msg, reply_markup=kb)
    elif update.effective_message:
        await update.effective_message.reply_text(msg, reply_markup=kb)


async def _ensure_access(update: Update, context: ContextTypes.DEFAULT_TYPE, allow_free_help: bool = False) -> bool:
    user = update.effective_user
    if not user:
        return False
    await _register_user(user)
    if await _check_banned(update):
        return False
    if not await _check_force_join(update, context):
        return False

    state = await read_state()
    if not is_owner(user.id):
        if state.get("sleep_mode", False):
            if update.effective_message:
                await update.effective_message.reply_text(plain_msg(["Bot sleep mode mein hai."]))
            return False
        if state.get("maintenance_mode", False) and not is_admin(state, user.id):
            if update.effective_message:
                await update.effective_message.reply_text(plain_msg(["Bot maintenance mode mein hai."]))
            return False

    if allow_free_help or has_bot_access(state, user.id):
        return True

    await _send_premium_gate(update)
    return False


async def _save_quiz_to_storage(
    context: ContextTypes.DEFAULT_TYPE,
    quiz_obj: Dict[str, Any],
) -> Optional[int]:
    state = await read_state()
    ch_id = int(state.get("storage_channel_id", 0) or 0)
    if not ch_id:
        return None
    fp = TEMP_DIR / f"{quiz_obj['quiz_id']}.json"
    try:
        payload_text = json.dumps(quiz_obj, ensure_ascii=False, indent=2)
        fp.write_text(payload_text, encoding="utf-8")
        caption = (
            f"Brand: {BRAND_NAME}\n"
            f"Quiz ID: {quiz_obj['quiz_id']}\n"
            f"Title: {quiz_obj['title']}\n"
            f"Questions: {len(quiz_obj.get('questions', []))}"
        )
        with open(fp, "rb") as f:
            sent = await context.bot.send_document(
                chat_id=ch_id,
                document=f,
                filename=f"{quiz_obj['quiz_id']}.json",
                caption=caption,
            )
        return sent.message_id if sent else None
    except Exception as exc:
        record_log(f"Storage channel upload failed: {exc}", level="ERROR")
        return None
    finally:
        fp.unlink(missing_ok=True)


async def _begin_quiz_setup_wizard(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    q_obj: Dict[str, Any],
    preset_mode: str = "exam",
) -> None:
    chat_id = update.effective_chat.id
    qid = q_obj["quiz_id"]
    pending = context.bot_data.setdefault("pending_quiz_cfg", {})
    pending[chat_id] = {
        "quiz_id": qid,
        "title": q_obj["title"],
        "questions": list(q_obj.get("questions", [])),
        "mode": preset_mode,
        "shuffle": "none",
        "timer": 20,
        "neg_mark": 0.0,
        "pos_mark": 1.0,
        "anti_cheat": False,
        "show_exp": False,
    }
    target_msg = update.callback_query.message if update.callback_query else update.effective_message
    if target_msg:
        await target_msg.reply_text(
            "Shuffle?",
            reply_markup=build_shuffle_keyboard(qid),
        )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    await _register_user(user)
    if await _check_banned(update):
        return
    if not await _check_force_join(update, context):
        return

    state = await read_state()

    if context.args:
        if not has_bot_access(state, user.id):
            await _send_premium_gate(update)
            return
        qid = context.args[0].strip().upper()
        q_obj = state.get("quizzes", {}).get(qid)
        if not q_obj:
            await update.effective_message.reply_text("Quiz not found.")
            return
        await _begin_quiz_setup_wizard(update, context, q_obj, preset_mode="exam")
        return

    reply_msg = update.effective_message.reply_to_message if update.effective_message else None
    if reply_msg and reply_msg.document:
        fname = (reply_msg.document.file_name or "").lower()
        if fname.endswith((".txt", ".md", ".json")):
            if not has_bot_access(state, user.id):
                await _send_premium_gate(update)
                return
            tg_file = await reply_msg.document.get_file()
            raw_bytes = await tg_file.download_as_bytearray()
            parsed = parse_quiz_text(raw_bytes.decode("utf-8", errors="ignore"), default_title=fname)
            if parsed["questions"]:
                temp_q = {
                    "quiz_id": f"TEMP-{int(time.time())}",
                    "title": parsed["title"],
                    "questions": parsed["questions"],
                }
                context.bot_data.setdefault("quizzes_ephemeral", {})[temp_q["quiz_id"]] = temp_q
                await _begin_quiz_setup_wizard(update, context, temp_q, preset_mode="exam")
                return

    if not has_bot_access(state, user.id):
        await _send_premium_gate(update)
        return

    reply_kb = build_category_reply_keyboard("home") if is_owner(user.id) else None
    welcome_lines = [
        f"Welcome to {BRAND_NAME} Quiz Bot.",
        f"Owner: {OWNER_USERNAME}",
        "Create quizzes with /create or reply to a .txt/.md/.json file with /start.",
        "Use /help to view commands.",
    ]
    await update.effective_message.reply_text(plain_msg(welcome_lines), reply_markup=reply_kb)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    lines = [
        f"{BRAND_NAME} Command Guide",
        "/start - Start bot or launch quiz with /start <quiz_id>",
        "/create - Create a new quiz step by step",
        "/done - Save created quiz",
        "/cancel - Cancel current action",
        "/myquizzes - List saved quizzes",
        "/start <quiz_id> - Setup shuffle, timer, marks & start quiz",
        "/fast, /slow, /normal, /pause, /resume, /stop - Live quiz controls",
        "/createhtml, /whtml, /html, /testseries, /txt2pdf, /result - HTML and PDF",
        "/redeem, /myplan - Redeem code and view active plan",
        "/owner - Owner panel",
    ]
    await update.effective_message.reply_text(plain_msg(lines))


async def cmd_features(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    lines = [
        f"{BRAND_NAME} Features",
        "- Interactive live quiz polls with shuffle, timer, negative marking & explanation options",
        "- Full-screen HTML quiz player (Exam and Practice modes + Question Navigator)",
        "- Hindi/Devanagari & English PDF test series (/testseries, /txt2pdf) with auto-cleanup",
        "- Plans, direct owner link, redeem codes, user search, ban/unban & storage channel sync",
    ]
    await update.effective_message.reply_text(plain_msg(lines))


async def cmd_redeem(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _check_banned(update):
        return
    await _register_user(update.effective_user)
    if not await _check_force_join(update, context):
        return

    if context.args:
        await _process_redeem_code(update, context, context.args[0].strip().upper())
        return

    context.user_data["awaiting"] = "redeem_code"
    await update.effective_message.reply_text("Please enter your redeem code.")


async def _process_redeem_code(update: Update, context: ContextTypes.DEFAULT_TYPE, code_str: str) -> None:
    user = update.effective_user
    if not user:
        return
    now = int(time.time())
    code_key = code_str.strip().upper()

    def _op(state: Dict[str, Any]) -> Dict[str, Any]:
        codes = state.setdefault("redeem_codes", {})
        rec = codes.get(code_key)
        if not rec:
            return {"ok": False, "reason": "Invalid redeem code."}
        if rec.get("used_by") is not None:
            return {"ok": False, "reason": "Redeem code already used."}

        plan_key = rec.get("plan_key", "premium")
        plan_info = state.get("plans", {}).get(plan_key, {})
        plan_title = plan_info.get("title", plan_key.title())
        dur_sec = int(rec.get("duration_seconds", 86400))
        rem_sec = int(plan_info.get("reminder_seconds", 7200 if dur_sec <= 86400 else 172800))

        existing = state.get("user_plans", {}).get(str(user.id), {})
        base_ts = max(now, int(existing.get("expires_at", 0)))
        new_exp = base_ts + dur_sec
        gen_id = existing.get("generated_id")
        if not gen_id or not gen_id.startswith(generate_plan_user_id(plan_key, user.id)[:6]):
            gen_id = generate_plan_user_id(plan_key, user.id)

        plan_entry = {
            "user_id": int(user.id),
            "plan_key": plan_key,
            "plan_title": plan_title,
            "generated_id": gen_id,
            "expires_at": new_exp,
            "duration_seconds": dur_sec,
            "duration_label": rec.get("duration_label") or format_duration(dur_sec),
            "reminder_seconds": rem_sec,
            "reminded": False,
            "code_used": code_key,
            "activated_at": now,
        }
        state.setdefault("user_plans", {})[str(user.id)] = plan_entry
        rec["used_by"] = int(user.id)
        rec["used_at"] = now
        return {"ok": True, "plan_entry": plan_entry}

    res = await mutate_state(_op)
    if not res.get("ok"):
        await update.effective_message.reply_text(res.get("reason", "Invalid code."))
        return

    pe = res["plan_entry"]
    u_name = _display_name(user)
    u_uname = _display_username(user)

    await update.effective_message.reply_text(
        plain_msg([
            "Plan Activated",
            f"Name: {u_name}",
            f"Username: {u_uname}",
            f"Numerical ID: {user.id}",
            f"User ID: {pe['generated_id']}",
            f"Plan: {pe['plan_title']}",
            f"Duration: {pe['duration_label']}",
            f"Valid Till: {format_timestamp(pe['expires_at'])}",
            f"Brand: {BRAND_NAME}",
        ])
    )

    try:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=plain_msg([
                "Redeem Alert",
                f"Name: {u_name}",
                f"Username: {u_uname}",
                f"Numerical ID: {user.id}",
                f"User ID: {pe['generated_id']}",
                f"Plan: {pe['plan_title']} ({pe['duration_label']})",
                f"Code Used: {pe['code_used']}",
            ]),
        )
    except Exception as exc:
        record_log(f"Failed to notify owner on redeem: {exc}", level="WARNING")


async def cmd_myplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    user = update.effective_user
    state = await read_state()
    active = get_active_plan(state, user.id)
    if is_owner(user.id):
        await update.effective_message.reply_text(
            plain_msg([
                f"Name: {_display_name(user)}",
                f"Username: {_display_username(user)}",
                f"Numerical ID: {user.id}",
                f"Role: Owner ({BRAND_NAME})",
            ])
        )
        return

    if not active:
        await _send_premium_gate(update)
        return

    await update.effective_message.reply_text(
        plain_msg([
            f"Name: {_display_name(user)}",
            f"Username: {_display_username(user)}",
            f"Numerical ID: {user.id}",
            f"User ID: {active['generated_id']}",
            f"Plan: {active['plan_title']}",
            f"Duration: {active.get('duration_label') or format_duration(active.get('duration_seconds', 0))}",
            f"Expires On: {format_timestamp(active['expires_at'])}",
            f"Brand: {BRAND_NAME}",
        ])
    )


async def cmd_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    state = await read_state()
    if context.args:
        qid = context.args[0].strip().upper()
        q_obj = state.get("quizzes", {}).get(qid)
        if q_obj:
            await update.effective_message.reply_text(
                plain_msg([
                    f"Quiz ID: {qid}",
                    f"Name: {q_obj.get('title')}",
                    f"Questions: {len(q_obj.get('questions', []))}",
                    f"Storage Msg ID: {q_obj.get('storage_msg_id') or 'Pending'}",
                    f"Brand: {BRAND_NAME}",
                ])
            )
            return
    await update.effective_message.reply_text(
        plain_msg([
            f"Bot: {BRAND_NAME} Quiz Bot",
            f"Owner: {OWNER_USERNAME}",
            f"Total quizzes: {len(state.get('quizzes', {}))}",
        ])
    )


async def cmd_leaders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    chat_id = update.effective_chat.id
    lb = context.bot_data.get("last_leaderboard", {}).get(chat_id)
    if not lb:
        await update.effective_message.reply_text("No leaderboard available for this chat yet.")
        return
    lines = [
        f"#{i+1} | {row['name']} | ✓{row['correct']} ✗{row['wrong']} | Score:{row['score']} | {row['pct']}%"
        for i, row in enumerate(lb[:10])
    ]
    await update.effective_message.reply_text(plain_msg(lines))


async def cmd_submit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    content = " ".join(context.args).strip()
    if not content and update.effective_message.reply_to_message:
        content = update.effective_message.reply_to_message.text or "[Attachment Submitted]"
    if not content:
        await update.effective_message.reply_text("Send /submit <details> or reply to a message.")
        return
    record_log(f"Submission from {update.effective_user.id}: {content[:80]}")
    await update.effective_message.reply_text(f"Submitted to {BRAND_NAME}.")


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    lang = context.user_data.get("lang", "HI/EN")
    await update.effective_message.reply_text(
        plain_msg([
            f"Brand: {BRAND_NAME}",
            f"Language: {lang}",
            "Use /lang hi or /lang en to change.",
        ])
    )


async def cmd_create(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    user = update.effective_user
    state = await read_state()
    if not has_admin_right(state, user.id, "quiz_create"):
        await update.effective_message.reply_text("You do not have permission to create quizzes.")
        return

    typed_name = " ".join(context.args).strip()
    if typed_name:
        context.user_data["quiz_draft"] = {"title": typed_name, "questions": []}
        context.user_data.pop("awaiting_quiz_name", None)
        await update.effective_message.reply_text(
            plain_msg([
                f"Name: {typed_name}",
                "Send questions, forward quiz polls, or a .txt/.md file. /cancel to abort.",
            ])
        )
        return

    context.user_data["awaiting_quiz_name"] = True
    context.user_data.pop("quiz_draft", None)
    await update.effective_message.reply_text("Send the quiz name.")


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    draft = context.user_data.get("quiz_draft")
    if not draft or not draft.get("questions"):
        await update.effective_message.reply_text("Add questions or send a file first before /done.")
        return

    def _save_q(st: Dict[str, Any]) -> Dict[str, Any]:
        qid = generate_quiz_id(st)
        q_item = {
            "quiz_id": qid,
            "title": draft["title"],
            "questions": draft["questions"],
            "created_by": int(update.effective_user.id),
            "created_at": int(time.time()),
            "expires_at": 0,
            "storage_msg_id": None,
        }
        st.setdefault("quizzes", {})[qid] = q_item
        return q_item

    saved = await mutate_state(_save_q)
    context.user_data.pop("quiz_draft", None)
    context.user_data.pop("awaiting_quiz_name", None)

    msg_id = await _save_quiz_to_storage(context, saved)
    if msg_id:
        await mutate_state(lambda st: st["quizzes"][saved["quiz_id"]].update({"storage_msg_id": msg_id}))

    promo_txt = (await read_state()).get("promo_message", "None")
    bot_uname = ""
    try:
        me = await context.bot.get_me()
        bot_uname = me.username or ""
    except Exception:
        pass

    card_lines = [
        "Quiz Created!",
        f"Name: {saved['title']}",
        f"Questions: {len(saved['questions'])}",
        "Timer: 20s",
        f"ID: {saved['quiz_id']}",
        "Type: free",
        "Correct marks: 1",
        "Negative marks: 0",
        "Shuffle: questions OFF, options OFF",
        f"Promo: {promo_txt}",
        f"Creator: {BRAND_NAME} ({OWNER_USERNAME})",
    ]
    await update.effective_message.reply_text(
        plain_msg(card_lines),
        reply_markup=build_quiz_created_keyboard(saved["quiz_id"], bot_username=bot_uname),
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    context.user_data.pop("quiz_draft", None)
    context.user_data.pop("awaiting_quiz_name", None)
    context.user_data.pop("awaiting", None)
    await update.effective_message.reply_text("Cancelled.")


async def cmd_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /edit <quiz_id>")
        return
    qid = context.args[0].strip().upper()
    state = await read_state()
    q_obj = state.get("quizzes", {}).get(qid)
    if not q_obj:
        await update.effective_message.reply_text("Quiz not found.")
        return
    context.user_data["editing_quiz_id"] = qid
    await update.effective_message.reply_text(
        plain_msg([
            f"Editing {qid} ({q_obj.get('title')})",
            "Send new title or new questions/file. Use /stopedit to finish.",
        ])
    )


async def cmd_stopedit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    context.user_data.pop("editing_quiz_id", None)
    await update.effective_message.reply_text("Edit mode stopped.")


async def cmd_del(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /del <quiz_id>")
        return
    qid = context.args[0].strip().upper()
    existed = await mutate_state(lambda st: st.get("quizzes", {}).pop(qid, None) is not None)
    await update.effective_message.reply_text(f"Deleted {qid}." if existed else "Quiz not found.")


async def cmd_clone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /clone <quiz_id>")
        return
    src_id = context.args[0].strip().upper()

    def _op(st: Dict[str, Any]) -> Optional[str]:
        src = st.get("quizzes", {}).get(src_id)
        if not src:
            return None
        new_id = generate_quiz_id(st)
        st["quizzes"][new_id] = {
            **src,
            "quiz_id": new_id,
            "title": f"{src.get('title')} (Copy)",
            "created_at": int(time.time()),
        }
        return new_id

    new_qid = await mutate_state(_op)
    await update.effective_message.reply_text(f"New Quiz ID: {new_qid}" if new_qid else "Quiz not found.")


async def cmd_myquizzes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    term = " ".join(context.args).strip().lower()
    quizzes = list(state.get("quizzes", {}).values())
    if term:
        quizzes = [q for q in quizzes if term in q.get("title", "").lower() or term in q.get("quiz_id", "").lower()]
    if not quizzes:
        await update.effective_message.reply_text("No quizzes found.")
        return

    lines = [
        "Your Quizzes (Page 1/1)",
        f"{BRAND_NAME} | Total quizzes: {len(quizzes)}",
        "",
    ]
    for idx, q in enumerate(quizzes[-15:], start=1):
        lines.append(f"{idx}. {q['title']}")
        lines.append(f"ID: {q['quiz_id']} | Qs: {len(q.get('questions', []))} | Free")
        lines.append(f"Start: /start {q['quiz_id']}")
        lines.append("")

    await update.effective_message.reply_text(plain_msg(lines).strip())


async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_myquizzes(update, context)


async def cmd_import(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    reply_msg = update.effective_message.reply_to_message if update.effective_message else None
    if reply_msg and reply_msg.document:
        tg_file = await reply_msg.document.get_file()
        raw_bytes = await tg_file.download_as_bytearray()
        parsed = parse_quiz_text(
            raw_bytes.decode("utf-8", errors="ignore"),
            default_title=reply_msg.document.file_name or "Imported Quiz",
        )
        if not parsed["questions"]:
            await update.effective_message.reply_text("No valid questions found in file.")
            return

        def _imp(st: Dict[str, Any]) -> Dict[str, Any]:
            qid = generate_quiz_id(st)
            item = {
                "quiz_id": qid,
                "title": parsed["title"],
                "questions": parsed["questions"],
                "created_by": int(update.effective_user.id),
                "created_at": int(time.time()),
                "expires_at": 0,
                "storage_msg_id": None,
            }
            st.setdefault("quizzes", {})[qid] = item
            return item

        saved = await mutate_state(_imp)
        msg_id = await _save_quiz_to_storage(context, saved)
        if msg_id:
            await mutate_state(lambda st: st["quizzes"][saved["quiz_id"]].update({"storage_msg_id": msg_id}))
        await update.effective_message.reply_text(
            plain_msg([
                "Quiz Imported",
                f"Name: {saved['title']}",
                f"ID: {saved['quiz_id']}",
                f"Questions: {len(saved['questions'])}",
            ])
        )
        return

    await update.effective_message.reply_text("Reply to a .txt, .md, or .json file with /import.")


async def cmd_duplicate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_clone(update, context)


async def cmd_expiry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("Usage: /expiry <quiz_id> <days|clear>")
        return
    qid = context.args[0].strip().upper()
    val = context.args[1].strip().lower()

    def _op(st: Dict[str, Any]) -> bool:
        q = st.get("quizzes", {}).get(qid)
        if not q:
            return False
        q["expires_at"] = 0 if val == "clear" else int(time.time()) + max(1, int(val)) * 86400
        return True

    ok = await mutate_state(_op)
    await update.effective_message.reply_text("Expiry updated." if ok else "Quiz not found.")


def _format_live_leaderboard(scores: Dict[int, Dict[str, Any]], total_qs: int) -> List[Dict[str, Any]]:
    rows = []
    for uid, s in scores.items():
        correct = int(s.get("correct", 0))
        wrong = int(s.get("wrong", 0))
        score = float(s.get("score", 0.0))
        elapsed = int(s.get("time_sec", 0))
        pct = round((correct / total_qs) * 100, 1) if total_qs > 0 else 0.0
        rows.append({
            "user_id": uid,
            "name": s.get("name", f"User_{uid}"),
            "correct": correct,
            "wrong": wrong,
            "score": score,
            "time_sec": elapsed,
            "pct": pct,
        })
    rows.sort(key=lambda r: (-r["score"], -r["correct"], r["time_sec"]))
    return rows


async def handle_poll_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ans = update.poll_answer
    if not ans or not ans.user:
        return
    poll_map: Dict[str, Dict[str, Any]] = context.bot_data.setdefault("poll_to_session", {})
    meta = poll_map.get(ans.poll_id)
    if not meta:
        return
    chat_id = meta.get("chat_id")
    correct_opt = int(meta.get("correct_option_id", 0))
    q_start_ts = int(meta.get("sent_at", int(time.time())))
    chosen = ans.option_ids[0] if ans.option_ids else -1

    sessions = context.bot_data.get("live_sessions", {})
    sess = sessions.get(chat_id)
    if not sess:
        return

    uid = int(ans.user.id)
    u_name = _display_name(ans.user)
    scores = sess.setdefault("scores", {})
    st = scores.setdefault(uid, {"name": u_name, "correct": 0, "wrong": 0, "score": 0.0, "time_sec": 0})
    st["name"] = u_name
    st["time_sec"] = int(st.get("time_sec", 0)) + max(1, int(time.time()) - q_start_ts)
    pos_m = float(sess.get("pos_mark", 1.0))
    neg_m = float(sess.get("neg_mark", 0.0))
    if chosen == correct_opt:
        st["correct"] = int(st.get("correct", 0)) + 1
        st["score"] = round(float(st.get("score", 0.0)) + pos_m, 2)
    elif chosen >= 0:
        st["wrong"] = int(st.get("wrong", 0)) + 1
        st["score"] = round(float(st.get("score", 0.0)) - neg_m, 2)


async def _launch_configured_quiz(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    cfg: Dict[str, Any],
) -> None:
    qs = list(cfg.get("questions", []))
    shuf = cfg.get("shuffle", "none")
    if shuf in ("questions", "both"):
        random.shuffle(qs)
    if shuf in ("options", "both"):
        for item in qs:
            opts = list(item.get("options", []))
            ans_i = int(item.get("answer_index", 0))
            corr_txt = opts[ans_i] if 0 <= ans_i < len(opts) else ""
            if len(opts) > 1:
                random.shuffle(opts)
                item["options"] = opts
                item["answer_index"] = opts.index(corr_txt) if corr_txt in opts else 0

    timer_per_q = max(5, int(cfg.get("timer", 20)))
    pos_m = float(cfg.get("pos_mark", 1.0))
    neg_m = float(cfg.get("neg_mark", 0.0))
    show_exp = bool(cfg.get("show_exp", False))
    title = cfg.get("title", "Quiz")

    sessions = context.bot_data.setdefault("live_sessions", {})
    sessions[chat_id] = {
        "title": title,
        "questions": qs,
        "index": 0,
        "delay": timer_per_q,
        "pos_mark": pos_m,
        "neg_mark": neg_m,
        "show_exp": show_exp,
        "paused": False,
        "scores": {},
        "active": True,
    }

    await context.bot.send_message(
        chat_id=chat_id,
        text=plain_msg([
            f"{title}",
            f"Questions: {len(qs)}",
            f"Timer: {timer_per_q}s per question",
            f"Correct mark: +{pos_m}",
            f"Negative: {neg_m if neg_m > 0 else 'None'}",
            "Starting now - good luck!",
        ]),
    )
    asyncio.create_task(_run_live_quiz_loop(context, chat_id))


async def _run_live_quiz_loop(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    sessions = context.bot_data.get("live_sessions", {})
    poll_map: Dict[str, Dict[str, Any]] = context.bot_data.setdefault("poll_to_session", {})
    try:
        while True:
            sess = sessions.get(chat_id)
            if not sess or not sess.get("active"):
                break
            if sess.get("paused"):
                await asyncio.sleep(1.5)
                continue
            idx = sess["index"]
            qs = sess["questions"]
            if idx >= len(qs):
                sess["active"] = False
                break

            q = qs[idx]
            opts = q.get("options", [])[:4]
            ans_idx = int(q.get("answer_index", 0))
            if ans_idx >= len(opts):
                ans_idx = 0
            exp = q.get("explanation") or None
            letters = ["A", "B", "C", "D"]
            labeled_opts = [
                f"{letters[i] if i < len(letters) else i+1}. {o}"[:100]
                for i, o in enumerate(opts)
            ]
            q_prompt = f"[{idx+1}/{len(qs)}] {q['question']}"[:300]

            try:
                sent_msg = await context.bot.send_poll(
                    chat_id=chat_id,
                    question=q_prompt,
                    options=labeled_opts,
                    type=Poll.QUIZ,
                    correct_option_id=ans_idx,
                    explanation=(exp[:200] if exp else None),
                    is_anonymous=False,
                )
                if sent_msg and sent_msg.poll:
                    poll_map[sent_msg.poll.id] = {
                        "chat_id": chat_id,
                        "correct_option_id": ans_idx,
                        "sent_at": int(time.time()),
                    }
            except Exception as exc:
                record_log(f"Poll send error: {exc}", level="WARNING")
                break

            sess["index"] = idx + 1
            delay = max(3, int(sess.get("delay", 20)))
            for _ in range(delay):
                if not sess.get("active"):
                    break
                while sess.get("paused") and sess.get("active"):
                    await asyncio.sleep(1)
                await asyncio.sleep(1)

            if sess.get("show_exp") and exp and sess.get("active"):
                try:
                    await context.bot.send_message(chat_id=chat_id, text=f"Explanation: {exp}")
                except Exception:
                    pass

        final_sess = sessions.get(chat_id)
        if final_sess:
            await context.bot.send_message(chat_id=chat_id, text="Calculating results...")
            lb_rows = _format_live_leaderboard(final_sess.get("scores", {}), len(final_sess.get("questions", [])))
            context.bot_data.setdefault("last_leaderboard", {})[chat_id] = lb_rows
            lines = [
                "Quiz Completed!",
                f"Quiz: {final_sess.get('title', 'Quiz')}",
                f"Total: {len(final_sess.get('questions', []))}",
                f"Brand: {BRAND_NAME}",
                "",
                "# | Name | ✓ | ✗ | Score | Time | %",
            ]
            for i, r in enumerate(lb_rows[:15]):
                m_part = r["time_sec"] // 60
                s_part = r["time_sec"] % 60
                lines.append(f"#{i+1} | {r['name']} | {r['correct']} | {r['wrong']} | {r['score']:.2f} | {m_part}m {s_part}s | {r['pct']}%")
            if not lb_rows:
                lines.append("No responses recorded.")
            await context.bot.send_message(chat_id=chat_id, text=plain_msg(lines))
    finally:
        sessions.pop(chat_id, None)
        record_log(f"Quiz session finished in chat {chat_id}. Running cleanup & auto-restart...")
        await trigger_clean_restart(reason=f"Quiz finished in chat {chat_id}", delay_seconds=1.5)


async def cmd_pace(update: Update, context: ContextTypes.DEFAULT_TYPE, seconds: int, label: str) -> None:
    if not await _ensure_access(update, context):
        return
    sess = context.bot_data.get("live_sessions", {}).get(update.effective_chat.id)
    if sess:
        sess["delay"] = seconds
    await update.effective_message.reply_text(f"Pace set to {label} ({seconds}s).")


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    sess = context.bot_data.get("live_sessions", {}).get(update.effective_chat.id)
    if sess:
        sess["paused"] = True
    await update.effective_message.reply_text("Quiz paused. Use /resume to continue.")


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    sess = context.bot_data.get("live_sessions", {}).get(update.effective_chat.id)
    if sess:
        sess["paused"] = False
    await update.effective_message.reply_text("Quiz resumed.")


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    chat_id = update.effective_chat.id
    sess = context.bot_data.get("live_sessions", {}).get(chat_id)
    if sess:
        sess["active"] = False
    await update.effective_message.reply_text("Calculating results...")
    lb_rows = _format_live_leaderboard((sess or {}).get("scores", {}), len((sess or {}).get("questions", [])))
    context.bot_data.setdefault("last_leaderboard", {})[chat_id] = lb_rows
    lines = [
        "Quiz Completed!",
        f"Quiz: {(sess or {}).get('title', 'Quiz')}",
        f"Total: {len((sess or {}).get('questions', []))}",
        f"Brand: {BRAND_NAME}",
        "",
        "# | Name | ✓ | ✗ | Score | Time | %",
    ]
    for i, r in enumerate(lb_rows[:15]):
        m_part = r["time_sec"] // 60
        s_part = r["time_sec"] % 60
        lines.append(f"#{i+1} | {r['name']} | {r['correct']} | {r['wrong']} | {r['score']:.2f} | {m_part}m {s_part}s | {r['pct']}%")
    if not lb_rows:
        lines.append("No responses recorded.")
    lines.append("")
    lines.append("Quiz stopped by admin.")
    await update.effective_message.reply_text(plain_msg(lines))
    await trigger_clean_restart(reason=f"Manual /stop in chat {chat_id}", delay_seconds=1.0)


async def cmd_pollquiz(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    qid = context.args[0].strip().upper() if context.args else ""
    state = await read_state()
    quizzes = list(state.get("quizzes", {}).values())
    q_obj = state.get("quizzes", {}).get(qid) if qid else (quizzes[-1] if quizzes else None)
    if not q_obj or not q_obj.get("questions"):
        await update.effective_message.reply_text("No quiz found to start.")
        return
    await _begin_quiz_setup_wizard(update, context, q_obj, preset_mode="exam")


async def cmd_pollstop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_stop(update, context)


async def cmd_poll2txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    reply_msg = update.effective_message.reply_to_message if update.effective_message else None
    polls_data: List[Dict[str, Any]] = []
    if reply_msg and reply_msg.poll:
        p = reply_msg.poll
        polls_data.append({
            "question": p.question,
            "options": [o.text for o in p.options],
            "correct_option_id": p.correct_option_id,
            "explanation": p.explanation,
        })
    if not polls_data:
        await update.effective_message.reply_text("Reply to a Telegram quiz poll with /poll2txt.")
        return
    txt_out = parse_polls_to_txt(polls_data, quiz_title=f"{BRAND_NAME} Polls")
    fp = TEMP_DIR / f"polls_{update.effective_user.id}.txt"
    fp.write_text(txt_out, encoding="utf-8")
    try:
        with open(fp, "rb") as f:
            await update.effective_message.reply_document(document=f, filename="polls.txt", caption=f"{BRAND_NAME} Poll Export")
    finally:
        fp.unlink(missing_ok=True)


async def cmd_createhtml(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    quizzes = list(state.get("quizzes", {}).values())
    qid = context.args[0].strip().upper() if context.args else ""
    q_obj = state.get("quizzes", {}).get(qid) if qid else (quizzes[-1] if quizzes else None)
    if not q_obj:
        await update.effective_message.reply_text("Create a quiz first or pass /createhtml <quiz_id>.")
        return
    html_path = build_html_quiz_file(
        quiz_id=q_obj["quiz_id"],
        title=q_obj["title"],
        questions=q_obj.get("questions", []),
        mode="exam",
        watermark=BRAND_NAME,
    )
    try:
        with open(html_path, "rb") as f:
            await update.effective_message.reply_document(
                document=f,
                filename=html_path.name,
                caption=f"{BRAND_NAME} - {q_obj['title']}",
            )
    finally:
        html_path.unlink(missing_ok=True)


async def cmd_whtml(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_createhtml(update, context)


async def cmd_html(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    cur = bool(context.chat_data.get("auto_html_report", False))
    context.chat_data["auto_html_report"] = not cur
    await update.effective_message.reply_text(
        "HTML Reports ENABLED. Use /html again to disable." if not cur else "HTML Reports DISABLED. Use /html again to enable."
    )


def _extract_kv_args(args: List[str]) -> Dict[str, str]:
    kv: Dict[str, str] = {}
    for raw in args:
        s = raw.strip()
        if "=" in s:
            k, v = s.split("=", 1)
            kv[k.strip().lower()] = v.strip().strip('"').strip("'")
    return kv


async def cmd_testseries(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    quizzes = list(state.get("quizzes", {}).values())
    if not quizzes:
        await update.effective_message.reply_text("No quizzes available to generate PDF.")
        return

    args = context.args or []
    kv = _extract_kv_args(args)
    mode = kv.get("mode", "normal").lower()
    sol_disp = kv.get("solution_display", "end").lower()
    highlight_hex = kv.get("color", "#16a34a")
    if not highlight_hex.startswith("#"):
        highlight_hex = f"#{highlight_hex}"
    shuffle_opt = (kv.get("shuffle", "").lower() in ("true", "1", "yes"))

    for a in args:
        al = a.lower()
        if al in ("inline", "keyonly", "highlight", "normal"):
            mode = al
        elif al == "shuffle":
            shuffle_opt = True

    chosen_qs: List[Dict[str, Any]] = []
    chosen_ids: List[str] = []
    for a in args:
        au = a.upper()
        if au in state.get("quizzes", {}):
            q_item = state["quizzes"][au]
            chosen_ids.append(q_item["quiz_id"])
            chosen_qs.extend(q_item.get("questions", []))

    if not chosen_qs:
        latest = quizzes[-1]
        chosen_ids = [latest["quiz_id"]]
        chosen_qs = latest.get("questions", [])

    id_part = "_".join(chosen_ids[:3])
    title_part = kv.get("title") or f"Test Series ({', '.join(chosen_ids)})"
    stem = f"{BRAND_NAME.replace('.', '_')}_{id_part}_{int(time.time())}"
    pdf_path = build_pdf_test_series(
        file_stem=stem,
        title=title_part,
        questions=chosen_qs,
        mode=mode,
        solution_display=sol_disp,
        highlight_hex=highlight_hex,
        watermark=state.get("default_watermark", BRAND_NAME),
        section=kv.get("section") or kv.get("section_hi") or "Test Series",
        shuffle_options=shuffle_opt,
        institute=kv.get("institute") or BRAND_NAME,
        tagline=kv.get("tagline", ""),
        address=kv.get("address", ""),
        time_label=kv.get("time", ""),
        marks_label=kv.get("marks", ""),
        test_number=kv.get("test_number", ""),
        series_code=kv.get("series", ""),
        marks_per_q=kv.get("marks_per_q", "1"),
        negative_mark=kv.get("negative", "0"),
        watermark_opacity=float(kv.get("watermark_opacity", "0.08") or "0.08"),
        font_size_en=int(kv.get("font_size_en", "10") or "10"),
        font_size_hi=int(kv.get("font_size_hi", "10") or "10"),
        bold_regional=(kv.get("bold_regional", "").lower() in ("true", "1", "yes")),
        omr=(kv.get("omr", "").lower() in ("true", "1", "yes")),
        logo_path=state.get("default_logo_path") or None,
    )
    try:
        with open(pdf_path, "rb") as f:
            await update.effective_message.reply_document(
                document=f,
                filename=pdf_path.name,
                caption=f"{BRAND_NAME} PDF Test Series ({mode})",
            )
    finally:
        cleanup_temp_dir(keep_dir=True)


async def cmd_txt2pdf(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    reply_msg = update.effective_message.reply_to_message if update.effective_message else None
    if not reply_msg or not reply_msg.document:
        await update.effective_message.reply_text("Reply to a .txt or .md file with /txt2pdf.")
        return
    fname = (reply_msg.document.file_name or "quiz.txt").lower()
    if not fname.endswith((".txt", ".md")):
        await update.effective_message.reply_text("Please reply to a .txt or .md file.")
        return

    tg_file = await reply_msg.document.get_file()
    raw_bytes = await tg_file.download_as_bytearray()
    parsed = parse_quiz_text(raw_bytes.decode("utf-8", errors="ignore"), default_title=fname)
    if not parsed["questions"]:
        await update.effective_message.reply_text("No valid questions found in file.")
        return

    kv = _extract_kv_args(context.args or [])
    mode = kv.get("mode", "normal").lower()
    sol_disp = kv.get("solution_display", "end").lower()
    stem = f"{BRAND_NAME.replace('.', '_')}_TXT2PDF_{int(time.time())}"
    pdf_path = build_pdf_test_series(
        file_stem=stem,
        title=kv.get("title") or parsed["title"],
        questions=parsed["questions"],
        mode=mode,
        solution_display=sol_disp,
        watermark=BRAND_NAME,
        section=kv.get("section") or "TXT Quiz PDF",
        shuffle_options=(kv.get("shuffle", "").lower() in ("true", "1", "yes")),
    )
    try:
        with open(pdf_path, "rb") as f:
            await update.effective_message.reply_document(
                document=f,
                filename=pdf_path.name,
                caption=f"{BRAND_NAME} TXT to PDF",
            )
    finally:
        cleanup_temp_dir(keep_dir=True)


async def cmd_result(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_testseries(update, context)


async def cmd_simple_reply(update: Update, context: ContextTypes.DEFAULT_TYPE, title: str, detail: str) -> None:
    if not await _ensure_access(update, context):
        return
    extra = f" ({' '.join(context.args)})" if context.args else ""
    await update.effective_message.reply_text(f"{title}: {detail}{extra}")


async def cmd_setwatermark(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    wm_val = " ".join(context.args).strip() or BRAND_NAME
    await mutate_state(lambda st: st.update({"default_watermark": wm_val}))
    await update.effective_message.reply_text(f"Watermark set to: {wm_val}")


async def cmd_removewatermark(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    await mutate_state(lambda st: st.update({"default_watermark": BRAND_NAME}))
    await update.effective_message.reply_text(f"Watermark reset to default: {BRAND_NAME}")


async def cmd_setlogo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    reply_msg = update.effective_message.reply_to_message if update.effective_message else None
    if reply_msg and reply_msg.photo:
        ph = reply_msg.photo[-1]
        tg_file = await ph.get_file()
        fp = TEMP_DIR / f"logo_{update.effective_user.id}.png"
        await tg_file.download_to_drive(custom_path=str(fp))
        await mutate_state(lambda st: st.update({"default_logo_path": str(fp)}))
        await update.effective_message.reply_text("Logo saved.")
        return
    await update.effective_message.reply_text("Reply to a photo with /setlogo to save logo.")


async def cmd_removelogo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    await mutate_state(lambda st: st.update({"default_logo_path": ""}))
    await update.effective_message.reply_text("Logo removed.")


async def cmd_batch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /batch <name> <quiz_id1,quiz_id2>")
        return
    bname = context.args[0].strip()
    qids = [x.strip().upper() for x in " ".join(context.args[1:]).split(",") if x.strip()]
    await mutate_state(lambda st: st.setdefault("batches", {}).update({bname: {"name": bname, "quiz_ids": qids}}))
    await update.effective_message.reply_text(f"Batch {bname} saved ({len(qids)} quizzes).")


async def cmd_batches(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    batches = state.get("batches", {})
    if not batches:
        await update.effective_message.reply_text("No batches found.")
        return
    lines = [f"{k}: {', '.join(v.get('quiz_ids', []))}" for k, v in batches.items()]
    await update.effective_message.reply_text(plain_msg(lines))


async def cmd_setpromo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    promo = " ".join(context.args).strip()
    if not promo:
        await update.effective_message.reply_text("Usage: /setpromo <text>")
        return
    await mutate_state(lambda st: st.update({"promo_message": promo}))
    await update.effective_message.reply_text(f"Promo updated: {promo}")


async def cmd_addfilter(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    word = " ".join(context.args).strip().lower()
    if not word:
        await update.effective_message.reply_text("Usage: /addfilter <word>")
        return
    await mutate_state(lambda st: st.setdefault("filters", []).append(word) if word not in st.get("filters", []) else None)
    await update.effective_message.reply_text(f"Filter added: {word}")


async def cmd_removefilter(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    word = " ".join(context.args).strip().lower()
    await mutate_state(lambda st: st["filters"].remove(word) if word in st.get("filters", []) else None)
    await update.effective_message.reply_text(f"Filter removed: {word}")


async def cmd_listfilters(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    fl = state.get("filters", [])
    await update.effective_message.reply_text(", ".join(fl) if fl else "No filters set.")


async def cmd_clearfilters(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    await mutate_state(lambda st: st.update({"filters": []}))
    await update.effective_message.reply_text("Filters cleared.")


async def cmd_add_autodel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    word = " ".join(context.args).strip().lower()
    if word:
        await mutate_state(lambda st: st.setdefault("auto_delete_words", []).append(word) if word not in st.get("auto_delete_words", []) else None)
    await update.effective_message.reply_text(f"Updated auto-delete word: {word}")


async def cmd_clearlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    await mutate_state(lambda st: st.update({"auto_delete_words": []}))
    await update.effective_message.reply_text("Auto-delete list cleared.")


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    await update.effective_message.reply_text(
        plain_msg([
            f"Brand: {BRAND_NAME}",
            f"Known Users: {len(state.get('known_users', {}))}",
            f"Saved Plans: {len(state.get('user_plans', {}))}",
            f"Banned Users: {len(state.get('banned_users', {}))}",
            f"Saved Quizzes: {len(state.get('quizzes', {}))}",
            f"Admins: {len(state.get('admins', {}))}",
        ])
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    await update.effective_message.reply_text(
        plain_msg([
            f"Brand: {BRAND_NAME}",
            f"Permissions: {state.get('permission_mode', 'owner_admin')}",
            f"Force Join: {state.get('force_join_mode', 'all')}",
            f"Maintenance: {'ON' if state.get('maintenance_mode') else 'OFF'}",
            f"Sleep Mode: {'ON' if state.get('sleep_mode') else 'OFF'}",
        ])
    )


async def cmd_donate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    await update.effective_message.reply_text(
        f"Support {BRAND_NAME}: {owner_dm_url()}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"Message {OWNER_USERNAME}", url=owner_dm_url())]]),
    )


async def _require_owner(update: Update) -> bool:
    user = update.effective_user
    if not user or not is_owner(user.id):
        if update.effective_message:
            await update.effective_message.reply_text("Owner only.")
        return False
    return True


async def cmd_owner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    await update.effective_message.reply_text(
        plain_msg([
            f"Owner Panel - {BRAND_NAME}",
            f"Owner: {OWNER_USERNAME}",
        ]),
        reply_markup=build_owner_main_menu(),
    )


async def cmd_addadmin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /addadmin <numerical_user_id>")
        return
    uid = int(context.args[0])
    await mutate_state(
        lambda st: st.setdefault("admins", {}).update({
            str(uid): {"user_id": uid, "rights": list(ALL_ADMIN_RIGHTS), "added_at": int(time.time())}
        })
    )
    await update.effective_message.reply_text(f"Admin added: {uid}")


async def cmd_remadmin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /remadmin <numerical_user_id>")
        return
    uid = context.args[0].strip()
    await mutate_state(lambda st: st.get("admins", {}).pop(uid, None))
    await update.effective_message.reply_text(f"Admin removed: {uid}")


async def cmd_adminrights(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if len(context.args) < 2 or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /adminrights <user_id> <all|quiz_create,quiz_run,...>")
        return
    uid = context.args[0].strip()
    rights_raw = context.args[1].strip().lower()
    rights = ["all"] if rights_raw == "all" else [r.strip() for r in rights_raw.split(",") if r.strip()]

    def _op(st: Dict[str, Any]) -> bool:
        adm = st.get("admins", {}).get(uid)
        if not adm:
            return False
        adm["rights"] = rights
        return True

    ok = await mutate_state(_op)
    await update.effective_message.reply_text(f"Rights updated: {', '.join(rights)}" if ok else "Admin not found.")


async def cmd_permissions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    await update.effective_message.reply_text(
        plain_msg([
            f"Access Lock: {state.get('permission_mode', 'owner_admin')}",
            f"Admin Rights: {state.get('admin_rights_mode', 'all')}",
            f"Force Join: {state.get('force_join_mode', 'all')}",
        ])
    )


async def cmd_setforcejoin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /setforcejoin @channel1 @channel2")
        return
    chats = [c.strip() for c in context.args if c.strip()]
    await mutate_state(lambda st: st.update({"force_join_chats": chats, "force_join_mode": "all"}))
    await update.effective_message.reply_text(f"Force join set: {', '.join(chats)}")


async def cmd_remforcejoin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /remforcejoin @channel")
        return
    target = context.args[0].strip()
    await mutate_state(
        lambda st: st.update({"force_join_chats": [c for c in st.get("force_join_chats", []) if c != target]})
    )
    await update.effective_message.reply_text(f"Removed: {target}")


async def cmd_listforcejoin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    chats = state.get("force_join_chats", [])
    await update.effective_message.reply_text(", ".join(chats) if chats else "No force join channels set.")


async def cmd_setstorage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /setstorage <-100xxxxxxxxxx>")
        return
    ch_id = int(context.args[0])
    await mutate_state(lambda st: st.update({"storage_channel_id": ch_id}))
    await update.effective_message.reply_text(f"Storage channel ID set: {ch_id}")


async def cmd_getfile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /getfile <quiz_id>")
        return
    qid = context.args[0].strip().upper()
    state = await read_state()
    q_obj = state.get("quizzes", {}).get(qid)
    if not q_obj:
        await update.effective_message.reply_text("Quiz not found.")
        return
    fp = TEMP_DIR / f"{qid}.json"
    fp.write_text(json.dumps(q_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        with open(fp, "rb") as f:
            await update.effective_message.reply_document(document=f, filename=fp.name, caption=f"{BRAND_NAME} - {qid}")
    finally:
        fp.unlink(missing_ok=True)


async def cmd_plans(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    plans = state.get("plans", {})
    lines = [
        f"{p.get('title')} ({k}): {p.get('duration_label')} | {p.get('price_label')}"
        for k, p in plans.items()
    ]
    await update.effective_message.reply_text(plain_msg(lines), reply_markup=build_plans_keyboard(plans))


async def cmd_addplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if len(context.args) < 3:
        await update.effective_message.reply_text("Usage: /addplan <key> <days> <Title>")
        return
    key = context.args[0].strip().lower()
    days = max(1, int(context.args[1]))
    title = " ".join(context.args[2:]).strip()
    await mutate_state(
        lambda st: st.setdefault("plans", {}).update({
            key: {
                "key": key,
                "title": title,
                "duration_label": f"{days} days",
                "duration_seconds": days * 86400,
                "reminder_seconds": 172800 if days > 1 else 7200,
                "price_label": "Custom",
                "description": title,
                "is_custom_days": False,
            }
        })
    )
    await update.effective_message.reply_text(f"Plan {key} ({title}, {days} days) saved.")


async def cmd_editplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_addplan(update, context)


async def cmd_delplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /delplan <key>")
        return
    key = context.args[0].strip().lower()
    await mutate_state(lambda st: st.get("plans", {}).pop(key, None))
    await update.effective_message.reply_text(f"Plan {key} deleted.")


async def cmd_genredeem(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    plan_key = context.args[0].strip().lower() if len(context.args) >= 1 else "ultimate"
    days = max(1, int(context.args[1])) if len(context.args) >= 2 and context.args[1].isdigit() else 1
    custom_code = context.args[2].strip().upper() if len(context.args) >= 3 else ""

    def _op(st: Dict[str, Any]) -> Dict[str, Any]:
        rand_part = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
        code = custom_code or f"MR-{plan_key[:3].upper()}-{days}D-{rand_part}"
        st.setdefault("redeem_codes", {})[code] = {
            "code": code,
            "plan_key": plan_key,
            "duration_seconds": days * 86400,
            "duration_label": f"{days} days",
            "created_at": int(time.time()),
            "used_by": None,
            "used_at": None,
        }
        return {"code": code, "plan_key": plan_key, "days": days}

    res = await mutate_state(_op)
    await update.effective_message.reply_text(
        plain_msg([
            "Redeem Code Generated",
            f"Code: {res['code']}",
            f"Plan: {res['plan_key'].title()}",
            f"Duration: {res['days']} days",
        ])
    )


async def cmd_grantplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if len(context.args) < 3 or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /grantplan <numerical_user_id> <plan_key> <days>")
        return
    uid = int(context.args[0])
    plan_key = context.args[1].strip().lower()
    days = max(1, int(context.args[2]))
    now = int(time.time())

    def _op(st: Dict[str, Any]) -> Dict[str, Any]:
        p_info = st.get("plans", {}).get(plan_key, {})
        gen_id = generate_plan_user_id(plan_key, uid)
        entry = {
            "user_id": uid,
            "plan_key": plan_key,
            "plan_title": p_info.get("title", f"{plan_key.title()} Plan"),
            "generated_id": gen_id,
            "expires_at": now + days * 86400,
            "duration_seconds": days * 86400,
            "duration_label": f"{days} days",
            "reminder_seconds": 172800 if days > 1 else 7200,
            "reminded": False,
            "code_used": "DIRECT_GRANT",
            "activated_at": now,
        }
        st.setdefault("user_plans", {})[str(uid)] = entry
        return entry

    entry = await mutate_state(_op)
    await update.effective_message.reply_text(
        plain_msg([
            f"Numerical ID: {uid}",
            f"User ID: {entry['generated_id']}",
            f"Plan: {entry['plan_title']} ({days} days)",
        ])
    )


async def cmd_revokeplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /revokeplan <user_id>")
        return
    uid = context.args[0].strip()
    await mutate_state(lambda st: st.get("user_plans", {}).pop(uid, None))
    await update.effective_message.reply_text(f"Plan revoked for {uid}.")


async def cmd_planusers(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Standard Plan", callback_data="plan_users:standard"),
            InlineKeyboardButton("Premium Plan", callback_data="plan_users:premium"),
        ],
        [
            InlineKeyboardButton("Max Plan", callback_data="plan_users:max"),
            InlineKeyboardButton("Ultimate Plan", callback_data="plan_users:ultimate"),
        ],
    ])
    await update.effective_message.reply_text("Select plan:", reply_markup=kb)


async def cmd_finduser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if context.args:
        await _show_find_user_card(update, context.args[0].strip())
        return
    context.user_data["awaiting"] = "find_user_id"
    await update.effective_message.reply_text("Enter User ID.")


async def _show_find_user_card(update: Update, query_id: str) -> None:
    state = await read_state()
    info = resolve_user_by_any_id(state, query_id)
    if not info:
        await update.effective_message.reply_text(f"No user found for {query_id}.")
        return
    uid = info["user_id"]
    action_btn = (
        InlineKeyboardButton("Unban This User", callback_data=f"do_unban:{uid}")
        if info["is_banned"]
        else InlineKeyboardButton("Ban This User", callback_data=f"do_ban:{uid}")
    )
    msg = plain_msg([
        "Find User",
        f"User ID: {info['generated_id']}",
        f"Name: {info['name']}",
        f"Username: {info['username']}",
        f"Numerical ID: {uid}",
        f"Status: {'Banned' if info['is_banned'] else 'Active'}",
    ])
    await update.effective_message.reply_text(msg, reply_markup=InlineKeyboardMarkup([[action_btn]]))


async def cmd_banmanager(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Ban User", callback_data="ban_mgr:prompt_ban"),
            InlineKeyboardButton("Banned Users", callback_data="ban_mgr:list"),
        ]
    ])
    await update.effective_message.reply_text("Ban User Manager:", reply_markup=kb)


async def cmd_banuser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if context.args:
        await _execute_ban_user(update, context, context.args[0].strip())
        return
    context.user_data["awaiting"] = "ban_user_id"
    await update.effective_message.reply_text("Enter User ID to ban.")


async def _execute_ban_user(update: Update, context: ContextTypes.DEFAULT_TYPE, target_id: str) -> None:
    state = await read_state()
    resolved = resolve_user_by_any_id(state, target_id)
    uid = resolved["user_id"] if resolved else (int(target_id) if target_id.lstrip("-").isdigit() else None)
    if not uid:
        await update.effective_message.reply_text(f"Invalid User ID: {target_id}")
        return
    if is_owner(uid):
        await update.effective_message.reply_text("Owner cannot be banned.")
        return

    name = resolved["name"] if resolved else f"User_{uid}"
    uname = resolved["username"] if resolved else "None"
    gen_id = resolved["generated_id"] if resolved else f"MR-BAN-{uid}"

    def _ban_op(st: Dict[str, Any]) -> None:
        st.setdefault("banned_users", {})[str(uid)] = {
            "user_id": int(uid),
            "generated_id": gen_id,
            "name": name,
            "username": uname,
            "banned_at": int(time.time()),
            "reason": "Banned by Owner",
        }

    await mutate_state(_ban_op)
    if update.effective_message:
        await update.effective_message.reply_text(
            plain_msg([
                "User Banned",
                f"Name: {name}",
                f"Username: {uname}",
                f"Numerical ID: {uid}",
                f"User ID: {gen_id}",
            ])
        )
    try:
        await context.bot.send_message(chat_id=uid, text="You have been banned by the owner.")
    except Exception:
        pass


async def cmd_bannedusers(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    banned = list(state.get("banned_users", {}).values())
    if not banned:
        await update.effective_message.reply_text("No banned users.")
        return
    lines = [
        f"Num ID: {b['user_id']} | User ID: {b.get('generated_id', '-')} | {b.get('name', '-')} ({b.get('username', 'None')})"
        for b in banned
    ]
    await update.effective_message.reply_text(plain_msg(lines))


async def cmd_unbanuser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if context.args:
        await _execute_unban_user(update, context, context.args[0].strip())
        return
    context.user_data["awaiting"] = "unban_search_id"
    await update.effective_message.reply_text("Enter User ID to unban.")


async def _execute_unban_user(update: Update, context: ContextTypes.DEFAULT_TYPE, target_id: str) -> None:
    state = await read_state()
    resolved = resolve_user_by_any_id(state, target_id)
    uid = resolved["user_id"] if resolved else (int(target_id) if target_id.lstrip("-").isdigit() else None)
    if not uid:
        await update.effective_message.reply_text(f"User ID not found: {target_id}")
        return

    removed = await mutate_state(lambda st: st.get("banned_users", {}).pop(str(uid), None))
    if not removed:
        await update.effective_message.reply_text("User is not banned.")
        return

    if update.effective_message:
        await update.effective_message.reply_text(
            plain_msg([
                "User Unbanned",
                f"Name: {removed.get('name', '-')}",
                f"Username: {removed.get('username', 'None')}",
                f"Numerical ID: {uid}",
                f"User ID: {removed.get('generated_id', '-')}",
            ])
        )
    try:
        await context.bot.send_message(chat_id=uid, text="You have been unbanned by the owner.")
    except Exception:
        pass


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    text = " ".join(context.args).strip()
    if not text and update.effective_message.reply_to_message:
        text = update.effective_message.reply_to_message.text or ""
    if not text:
        context.user_data["awaiting"] = "broadcast_msg"
        await update.effective_message.reply_text("Enter broadcast message.")
        return
    await _run_broadcast(update, context, text)


async def _run_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    state = await read_state()
    uids = list(state.get("known_users", {}).keys())
    sent_ok = 0
    for uid_s in uids:
        try:
            await context.bot.send_message(chat_id=int(uid_s), text=f"{BRAND_NAME}: {text}")
            sent_ok += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await update.effective_message.reply_text(f"Broadcast delivered to {sent_ok}/{len(uids)} users.")


async def cmd_maintenance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    new_val = await mutate_state(lambda st: st.update({"maintenance_mode": not bool(st.get("maintenance_mode", False))}) or st["maintenance_mode"])
    await update.effective_message.reply_text(f"Maintenance mode: {'ON' if new_val else 'OFF'}")


async def cmd_sleep(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    await mutate_state(lambda st: st.update({"sleep_mode": True}))
    await update.effective_message.reply_text("Sleep mode enabled. Use /wake to wake up.")


async def cmd_wake(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    await mutate_state(lambda st: st.update({"sleep_mode": False}))
    await update.effective_message.reply_text("Bot is awake and active.")


async def cmd_logs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    limit = int(context.args[0]) if context.args and context.args[0].isdigit() else 25
    await update.effective_message.reply_text(get_logs(limit=limit)[-3500:])


async def cmd_livelog(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    await update.effective_message.reply_text(get_logs(limit=40)[-3500:])


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    fp = TEMP_DIR / f"backup_{BRAND_NAME.replace('.', '_')}_{int(time.time())}.json"
    fp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        with open(fp, "rb") as f:
            await update.effective_message.reply_document(document=f, filename=fp.name, caption=f"{BRAND_NAME} Backup")
    finally:
        fp.unlink(missing_ok=True)


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    user = query.from_user
    await _register_user(user)
    if await _check_banned(update):
        return

    data = query.data or ""
    await query.answer()
    chat_id = query.message.chat.id if query.message else user.id
    pending_all = context.bot_data.setdefault("pending_quiz_cfg", {})

    if data == "verify_force_join":
        if await _check_force_join(update, context):
            await query.message.reply_text(f"Verified. Welcome to {BRAND_NAME}.")
        return

    if data.startswith("play_init:"):
        _, qid, mode_sel = data.split(":", 2)
        state = await read_state()
        q_obj = state.get("quizzes", {}).get(qid) or context.bot_data.get("quizzes_ephemeral", {}).get(qid)
        if not q_obj:
            await query.message.reply_text("Quiz not found.")
            return
        await _begin_quiz_setup_wizard(update, context, q_obj, preset_mode=mode_sel)
        return

    if data.startswith("cfg_shuf:"):
        _, qid, shuf_val = data.split(":", 2)
        cfg = pending_all.get(chat_id) or {"quiz_id": qid, "timer": 20}
        cfg["shuffle"] = shuf_val
        pending_all[chat_id] = cfg
        await query.message.reply_text(
            "Timer per question?\nSelect a time - Start button will appear after.",
            reply_markup=build_timer_keyboard(qid, default_sec=int(cfg.get("timer", 20))),
        )
        return

    if data.startswith("cfg_tmr:"):
        _, qid, t_val = data.split(":", 2)
        cfg = pending_all.get(chat_id) or {"quiz_id": qid}
        cfg["timer"] = int(t_val) if t_val.isdigit() else 20
        pending_all[chat_id] = cfg
        await query.message.reply_text(
            f"Negative marking? (applied on correct mark {cfg.get('pos_mark', 1.0)})",
            reply_markup=build_neg_keyboard(qid),
        )
        return

    if data.startswith("cfg_neg:"):
        _, qid, n_val = data.split(":", 2)
        cfg = pending_all.get(chat_id) or {"quiz_id": qid}
        cfg["neg_mark"] = float(n_val)
        pending_all[chat_id] = cfg
        await query.message.reply_text(
            plain_msg([
                "Anti-Cheat Detection?",
                "Warning: Users found using a double/duplicate account to cheat will be auto-kicked from the group.",
            ]),
            reply_markup=build_anticheat_keyboard(qid),
        )
        return

    if data.startswith("cfg_ac:"):
        _, qid, ac_val = data.split(":", 2)
        cfg = pending_all.get(chat_id) or {"quiz_id": qid}
        cfg["anti_cheat"] = (ac_val == "1")
        pending_all[chat_id] = cfg
        await query.message.reply_text(
            plain_msg([
                "Show explanation after each question?",
                "If Yes, the explanation will be sent as a separate message after each poll closes.",
            ]),
            reply_markup=build_exp_keyboard(qid),
        )
        return

    if data.startswith("cfg_exp:"):
        _, qid, exp_val = data.split(":", 2)
        cfg = pending_all.get(chat_id) or {"quiz_id": qid}
        cfg["show_exp"] = (exp_val == "1")
        pending_all[chat_id] = cfg
        await query.message.reply_text(
            plain_msg([
                "Correct mark per question?",
                "Or tap Quick Start to launch immediately with all defaults.",
            ]),
            reply_markup=build_pos_mark_keyboard(qid),
        )
        return

    if data.startswith("cfg_pos:"):
        _, qid, p_val = data.split(":", 2)
        cfg = pending_all.get(chat_id) or {"quiz_id": qid}
        cfg["pos_mark"] = float(p_val)
        pending_all[chat_id] = cfg
        await query.message.reply_text(
            plain_msg([
                f"Timer set: {cfg.get('timer', 20)}s",
                "All set! Press Start when ready.",
            ]),
            reply_markup=build_ready_start_keyboard(qid),
        )
        return

    if data.startswith("cfg_quick:"):
        qid = data.split(":", 1)[1]
        state = await read_state()
        q_obj = state.get("quizzes", {}).get(qid) or context.bot_data.get("quizzes_ephemeral", {}).get(qid)
        cfg = pending_all.get(chat_id) or {}
        if q_obj and not cfg.get("questions"):
            cfg = {
                "quiz_id": qid,
                "title": q_obj["title"],
                "questions": list(q_obj.get("questions", [])),
                "timer": 20,
                "pos_mark": 1.0,
                "neg_mark": 0.0,
                "shuffle": "none",
                "show_exp": False,
            }
        if cfg.get("questions"):
            pending_all.pop(chat_id, None)
            await _launch_configured_quiz(context, chat_id, cfg)
        else:
            await query.message.reply_text("Quiz not found.")
        return

    if data.startswith("cfg_launch:"):
        qid = data.split(":", 1)[1]
        state = await read_state()
        q_obj = state.get("quizzes", {}).get(qid) or context.bot_data.get("quizzes_ephemeral", {}).get(qid)
        cfg = pending_all.pop(chat_id, None)
        if not cfg and q_obj:
            cfg = {
                "quiz_id": qid,
                "title": q_obj["title"],
                "questions": list(q_obj.get("questions", [])),
                "timer": 20,
                "pos_mark": 1.0,
                "neg_mark": 0.0,
                "shuffle": "none",
                "show_exp": False,
            }
        if cfg and cfg.get("questions"):
            await _launch_configured_quiz(context, chat_id, cfg)
        else:
            await query.message.reply_text("Quiz not found.")
        return

    if data.startswith("plan_select:"):
        plan_key = data.split(":", 1)[1]
        state = await read_state()
        p_info = state.get("plans", {}).get(plan_key, {})
        if plan_key == "ultimate" or p_info.get("is_custom_days"):
            context.user_data["awaiting"] = "ultimate_days"
            context.user_data["selected_plan_key"] = plan_key
            await query.message.reply_text("How many days do you want?")
        else:
            days = max(1, int(p_info.get("duration_seconds", 86400)) // 86400)
            p_title = p_info.get("title", plan_key.title())
            p_price = p_info.get("price_label", "Custom")
            summary = _build_payment_redirect_text(user, p_title, days, p_price)
            await query.message.reply_text(
                summary,
                reply_markup=build_send_to_admin_keyboard(plan_key, days),
            )
        return

    if data.startswith("send_admin:"):
        parts = data.split(":")
        plan_key = parts[1] if len(parts) > 1 else "ultimate"
        days = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        state = await read_state()
        p_info = state.get("plans", {}).get(plan_key, {})
        p_title = p_info.get("title", "Ultimate Plan")
        p_price = p_info.get("price_label", "Custom")
        req_entry = {
            "user_id": int(user.id),
            "name": _display_name(user),
            "username": _display_username(user),
            "plan_key": plan_key,
            "plan_title": p_title,
            "days": days,
            "requested_at": int(time.time()),
        }
        await mutate_state(lambda st: st.setdefault("plan_requests", []).append(req_entry))
        try:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=plain_msg([
                    "New Plan Request",
                    f"Name: {req_entry['name']}",
                    f"Username: {req_entry['username']}",
                    f"Numerical ID: {user.id}",
                    f"Plan: {p_title}",
                    f"Requested Days: {days} ({p_price})",
                    f"Generate code: /genredeem {plan_key} {days}",
                ]),
            )
        except Exception as exc:
            record_log(f"Error sending plan request to owner: {exc}", level="WARNING")

        redirect_msg = _build_payment_redirect_text(user, p_title, days, p_price)
        await query.message.reply_text(
            plain_msg([
                "Request sent to admin.",
                f"Direct message {OWNER_USERNAME} below for payment QR:",
                "",
                redirect_msg,
            ]),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"Open {OWNER_USERNAME} Chat", url=owner_dm_url())],
                [InlineKeyboardButton("Redeem Code", callback_data="redeem_prompt")],
            ]),
        )
        return

    if data == "redeem_prompt":
        context.user_data["awaiting"] = "redeem_code"
        await query.message.reply_text("Please enter your redeem code.")
        return

    if not is_owner(user.id):
        await query.message.reply_text("Owner only.")
        return

    if data == "menu:home":
        await query.message.edit_text(f"Owner Panel - {BRAND_NAME}", reply_markup=build_owner_main_menu())
    elif data.startswith("menu:"):
        sec = data.split(":", 1)[1]
        await query.message.edit_text(f"Owner Menu - {sec}", reply_markup=build_owner_submenu(sec))
    elif data.startswith("cmd_hint:"):
        await query.message.reply_text(f"Command: {data.split(':', 1)[1]}")
    elif data.startswith("quick:"):
        q_cmd = data.split(":", 1)[1]
        dispatch = {
            "/listforcejoin": cmd_listforcejoin,
            "/backup": cmd_backup,
            "/logs": cmd_logs,
            "/livelog": cmd_livelog,
            "/plans": cmd_plans,
            "/planusers": cmd_planusers,
            "/finduser": cmd_finduser,
            "/banmanager": cmd_banmanager,
            "/bannedusers": cmd_bannedusers,
            "/unbanuser": cmd_unbanuser,
            "/create": cmd_create,
            "/done": cmd_done,
            "/cancel": cmd_cancel,
            "/myquizzes": cmd_myquizzes,
            "/html": cmd_html,
            "/fast": lambda u, c: cmd_pace(u, c, 7, "Fast"),
            "/slow": lambda u, c: cmd_pace(u, c, 25, "Slow"),
            "/normal": lambda u, c: cmd_pace(u, c, 15, "Normal"),
            "/pause": cmd_pause,
            "/resume": cmd_resume,
            "/stop": cmd_stop,
        }
        fn = dispatch.get(q_cmd)
        if fn:
            await fn(update, context)
    elif data == "toggle:maintenance":
        await cmd_maintenance(update, context)
    elif data == "toggle:sleep":
        await cmd_sleep(update, context)
    elif data == "toggle:wake":
        await cmd_wake(update, context)
    elif data == "toggle:cleanup_restart":
        await query.message.reply_text("Cleaning temp files and restarting...")
        await trigger_clean_restart(reason="Owner panel cleanup/restart", delay_seconds=1.0)
    elif data.startswith("plan_users:"):
        p_key = data.split(":", 1)[1]
        state = await read_state()
        matches = []
        for uid_s, up in state.get("user_plans", {}).items():
            if up.get("plan_key") == p_key:
                k = state.get("known_users", {}).get(uid_s, {})
                matches.append(
                    f"User ID: {up.get('generated_id', '-')} | Name: {k.get('name', '-')} | Username: {k.get('username', 'None')} | Num ID: {uid_s}"
                )
        await query.message.reply_text(plain_msg(matches if matches else ["No users found in this plan."]))
    elif data == "ban_mgr:prompt_ban":
        context.user_data["awaiting"] = "ban_user_id"
        await query.message.reply_text("Enter User ID to ban.")
    elif data == "ban_mgr:list":
        await cmd_bannedusers(update, context)
    elif data.startswith("do_ban:"):
        await _execute_ban_user(update, context, data.split(":", 1)[1])
    elif data.startswith("do_unban:"):
        await _execute_unban_user(update, context, data.split(":", 1)[1])


async def text_and_reply_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user:
        return
    await _register_user(user)
    if await _check_banned(update):
        return

    txt = (msg.text or "").strip()

    if is_owner(user.id) and txt:
        cat_switch = {
            "Owner Panel": ("owner_panel", "Owner Panel buttons opened."),
            "Plans Panel": ("plans_panel", "Plans Panel buttons opened."),
            "Quiz Panel": ("quiz_panel", "Quiz Panel buttons opened."),
            "Live Panel": ("live_panel", "Live Panel buttons opened."),
            "System Panel": ("system_panel", "System Panel buttons opened."),
            "Main Menu": ("home", "Main Menu opened."),
        }
        if txt in cat_switch:
            cat_key, label_txt = cat_switch[txt]
            await msg.reply_text(label_txt, reply_markup=build_category_reply_keyboard(cat_key))
            return

        shortcut_cmd_map = {
            "Add Admin": cmd_addadmin,
            "Rem Admin": cmd_remadmin,
            "Admin Rights": cmd_adminrights,
            "Permissions": cmd_permissions,
            "Broadcast": cmd_broadcast,
            "Maintenance": cmd_maintenance,
            "Sleep Mode": cmd_sleep,
            "Wake Up": cmd_wake,
            "Plans": cmd_plans,
            "Add Plan": cmd_addplan,
            "Gen Redeem": cmd_genredeem,
            "Grant Plan": cmd_grantplan,
            "Revoke Plan": cmd_revokeplan,
            "Plan Users": cmd_planusers,
            "Find User": cmd_finduser,
            "Ban Manager": cmd_banmanager,
            "Create Quiz": cmd_create,
            "Done": cmd_done,
            "Cancel": cmd_cancel,
            "My Quizzes": cmd_myquizzes,
            "Import Quiz": cmd_import,
            "Duplicate Quiz": cmd_duplicate,
            "Set Expiry": cmd_expiry,
            "HTML Report": cmd_html,
            "Fast": lambda u, c: cmd_pace(u, c, 7, "Fast"),
            "Slow": lambda u, c: cmd_pace(u, c, 25, "Slow"),
            "Normal": lambda u, c: cmd_pace(u, c, 15, "Normal"),
            "Pause": cmd_pause,
            "Resume": cmd_resume,
            "Stop Quiz": cmd_stop,
            "PDF Series": cmd_testseries,
            "Set Storage": cmd_setstorage,
            "Set Force Join": cmd_setforcejoin,
            "List Force Join": cmd_listforcejoin,
            "Rem Force Join": cmd_remforcejoin,
            "Get Quiz File": cmd_getfile,
            "Logs": cmd_logs,
            "Live Log": cmd_livelog,
            "Backup": cmd_backup,
            "Clean & Restart": lambda u, c: trigger_clean_restart("Owner panel clean & restart", 1.0),
        }
        if txt in shortcut_cmd_map:
            await shortcut_cmd_map[txt](update, context)
            return

    if context.user_data.get("awaiting_quiz_name") and txt:
        context.user_data.pop("awaiting_quiz_name", None)
        context.user_data["quiz_draft"] = {"title": txt, "questions": []}
        await msg.reply_text(
            plain_msg([
                f"Name: {txt}",
                "Send questions, forward quiz polls, or a .txt/.md file. /cancel to abort.",
            ])
        )
        return

    awaiting = context.user_data.get("awaiting")
    if awaiting and txt:
        context.user_data.pop("awaiting", None)
        if awaiting == "redeem_code":
            await _process_redeem_code(update, context, txt)
            return
        if awaiting == "ultimate_days":
            days_num = int(txt) if txt.isdigit() and int(txt) > 0 else 1
            p_key = context.user_data.get("selected_plan_key", "ultimate")
            p_info = (await read_state()).get("plans", {}).get(p_key, {})
            p_title = p_info.get("title", "Ultimate Plan")
            p_price = p_info.get("price_label", "Custom")
            redirect_txt = _build_payment_redirect_text(user, p_title, days_num, p_price)
            await msg.reply_text(
                plain_msg([
                    f"{days_num} days selected.",
                    f"Direct message {OWNER_USERNAME} below for payment QR:",
                    "",
                    redirect_txt,
                ]),
                reply_markup=build_send_to_admin_keyboard(p_key, days_num),
            )
            return
        if awaiting == "find_user_id":
            await _show_find_user_card(update, txt)
            return
        if awaiting == "ban_user_id":
            await _execute_ban_user(update, context, txt)
            return
        if awaiting == "unban_search_id":
            await _show_find_user_card(update, txt)
            return
        if awaiting == "broadcast_msg":
            await _run_broadcast(update, context, txt)
            return

    if not await _ensure_access(update, context):
        return

    if msg.document:
        fname = (msg.document.file_name or "").lower()
        if fname.endswith((".txt", ".md", ".json")):
            tg_file = await msg.document.get_file()
            raw_bytes = await tg_file.download_as_bytearray()
            draft = context.user_data.get("quiz_draft")
            default_t = draft.get("title", fname) if draft else fname
            parsed = parse_quiz_text(raw_bytes.decode("utf-8", errors="ignore"), default_title=default_t)
            if parsed["questions"]:
                if draft is not None:
                    draft["questions"].extend(parsed["questions"])
                    await msg.reply_text(
                        plain_msg([
                            f"{len(parsed['questions'])} questions processed! Total: {len(draft['questions'])}",
                            "Send more or /done",
                        ])
                    )
                else:
                    def _auto_save(st: Dict[str, Any]) -> Dict[str, Any]:
                        qid = generate_quiz_id(st)
                        item = {
                            "quiz_id": qid,
                            "title": parsed["title"],
                            "questions": parsed["questions"],
                            "created_by": int(user.id),
                            "created_at": int(time.time()),
                            "expires_at": 0,
                            "storage_msg_id": None,
                        }
                        st.setdefault("quizzes", {})[qid] = item
                        return item

                    saved = await mutate_state(_auto_save)
                    s_msg_id = await _save_quiz_to_storage(context, saved)
                    if s_msg_id:
                        await mutate_state(lambda st: st["quizzes"][saved["quiz_id"]].update({"storage_msg_id": s_msg_id}))
                    await msg.reply_text(
                        plain_msg([
                            f"{len(saved['questions'])} questions processed! Total: {len(saved['questions'])}",
                            f"ID: {saved['quiz_id']}",
                            "Send more or /done",
                        ])
                    )
            return

    if txt:
        editing_qid = context.user_data.get("editing_quiz_id")
        if editing_qid:
            parsed_edit = parse_quiz_text(txt, default_title=txt)
            if parsed_edit["questions"]:
                await mutate_state(
                    lambda st: st.get("quizzes", {}).get(editing_qid, {}).update({
                        "questions": parsed_edit["questions"],
                        "title": parsed_edit["title"] if parsed_edit["title"] != txt else st["quizzes"][editing_qid]["title"],
                    })
                )
            else:
                await mutate_state(lambda st: st.get("quizzes", {}).get(editing_qid, {}).update({"title": txt}))
            await msg.reply_text(f"Updated {editing_qid}.")
            return

        draft = context.user_data.get("quiz_draft")
        if draft is not None:
            parsed = parse_quiz_text(txt, default_title=draft.get("title", "Quiz"))
            if parsed["questions"]:
                draft["questions"].extend(parsed["questions"])
                await msg.reply_text(
                    plain_msg([
                        f"{len(parsed['questions'])} questions processed! Total: {len(draft['questions'])}",
                        "Send more or /done",
                    ])
                )


async def expiry_reminder_loop(app: Application) -> None:
    while True:
        await asyncio.sleep(60)
        try:
            now = int(time.time())
            to_notify: List[Dict[str, Any]] = []

            def _scan(st: Dict[str, Any]) -> None:
                for uid_s, up in st.get("user_plans", {}).items():
                    if up.get("reminded"):
                        continue
                    exp = int(up.get("expires_at", 0))
                    rem_sec = int(up.get("reminder_seconds", 7200))
                    if exp > now and (exp - now) <= rem_sec:
                        up["reminded"] = True
                        to_notify.append({
                            "user_id": int(uid_s),
                            "plan_title": up.get("plan_title", "Plan"),
                            "generated_id": up.get("generated_id", "-"),
                            "remaining_text": format_duration(exp - now),
                        })

            await mutate_state(_scan)
            for item in to_notify:
                try:
                    await app.bot.send_message(
                        chat_id=item["user_id"],
                        text=plain_msg([
                            f"Your {item['plan_title']} expires in {item['remaining_text']}.",
                            f"User ID: {item['generated_id']}",
                            f"Contact {OWNER_USERNAME} for renewal.",
                        ]),
                    )
                except Exception:
                    pass
        except Exception as exc:
            record_log(f"Expiry reminder loop warning: {exc}", level="WARNING")


async def post_init(app: Application) -> None:
    cleanup_temp_dir(keep_dir=True)
    runner = await start_health_server(app.bot_data)
    app.bot_data["health_runner"] = runner
    app.bot_data["reminder_task"] = asyncio.create_task(expiry_reminder_loop(app))
    record_log(f"Advance Sanskari Quiz Bot ({BRAND_NAME}) initialized successfully.")


async def post_shutdown(app: Application) -> None:
    task = app.bot_data.get("reminder_task")
    if task:
        task.cancel()
    runner = app.bot_data.get("health_runner")
    if runner:
        await runner.cleanup()
    cleanup_temp_dir(keep_dir=True)


def ensure_event_loop() -> asyncio.AbstractEventLoop:
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError("Loop is closed")
        return loop
    except Exception:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        return loop


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing!")

    loop = ensure_event_loop()
    asyncio.set_event_loop(loop)

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("features", cmd_features))
    application.add_handler(CommandHandler("redeem", cmd_redeem))
    application.add_handler(CommandHandler("myplan", cmd_myplan))
    application.add_handler(CommandHandler("info", cmd_info))
    application.add_handler(CommandHandler(["leaders", "aspirants"], cmd_leaders))
    application.add_handler(CommandHandler("submit", cmd_submit))
    application.add_handler(CommandHandler("settings", cmd_settings))

    application.add_handler(CommandHandler("create", cmd_create))
    application.add_handler(CommandHandler("done", cmd_done))
    application.add_handler(CommandHandler("cancel", cmd_cancel))
    application.add_handler(CommandHandler("edit", cmd_edit))
    application.add_handler(CommandHandler("stopedit", cmd_stopedit))
    application.add_handler(CommandHandler("del", cmd_del))
    application.add_handler(CommandHandler("clone", cmd_clone))
    application.add_handler(CommandHandler("myquizzes", cmd_myquizzes))
    application.add_handler(CommandHandler("search", cmd_search))
    application.add_handler(CommandHandler("import", cmd_import))
    application.add_handler(CommandHandler("duplicate", cmd_duplicate))
    application.add_handler(CommandHandler("expiry", cmd_expiry))

    application.add_handler(CommandHandler("fast", lambda u, c: cmd_pace(u, c, 7, "Fast")))
    application.add_handler(CommandHandler("slow", lambda u, c: cmd_pace(u, c, 25, "Slow")))
    application.add_handler(CommandHandler("normal", lambda u, c: cmd_pace(u, c, 15, "Normal")))
    application.add_handler(CommandHandler("pause", cmd_pause))
    application.add_handler(CommandHandler("resume", cmd_resume))
    application.add_handler(CommandHandler("stop", cmd_stop))
    application.add_handler(CommandHandler("pollquiz", cmd_pollquiz))
    application.add_handler(CommandHandler("pollstop", cmd_pollstop))
    application.add_handler(CommandHandler("poll2txt", cmd_poll2txt))

    application.add_handler(CommandHandler("createhtml", cmd_createhtml))
    application.add_handler(CommandHandler("whtml", cmd_whtml))
    application.add_handler(CommandHandler("html", cmd_html))
    application.add_handler(CommandHandler(["testseries", "tsr", "mocktest", "mock"], cmd_testseries))
    application.add_handler(CommandHandler("txt2pdf", cmd_txt2pdf))
    application.add_handler(CommandHandler("result", cmd_result))

    application.add_handler(CommandHandler("tbsearch", lambda u, c: cmd_simple_reply(u, c, "Search", "Ready")))
    application.add_handler(CommandHandler("tblogin", lambda u, c: cmd_simple_reply(u, c, "Session", "Logged in")))
    application.add_handler(CommandHandler("tblogout", lambda u, c: cmd_simple_reply(u, c, "Session", "Logged out")))
    application.add_handler(CommandHandler("lang", lambda u, c: cmd_simple_reply(u, c, "Language", " ".join(c.args) or "HI/EN")))
    application.add_handler(CommandHandler("trans", lambda u, c: cmd_simple_reply(u, c, "Translate", "Ready")))
    application.add_handler(CommandHandler("summary", lambda u, c: cmd_simple_reply(u, c, "Summary", "Ready")))
    application.add_handler(CommandHandler("solve", lambda u, c: cmd_simple_reply(u, c, "Solve", "Ready")))
    application.add_handler(CommandHandler("assignment", lambda u, c: cmd_simple_reply(u, c, "Assignment", "Ready")))
    application.add_handler(CommandHandler("setwatermark", cmd_setwatermark))
    application.add_handler(CommandHandler("removewatermark", cmd_removewatermark))
    application.add_handler(CommandHandler("setlogo", cmd_setlogo))
    application.add_handler(CommandHandler("removelogo", cmd_removelogo))
    application.add_handler(CommandHandler("batch", cmd_batch))
    application.add_handler(CommandHandler("batches", cmd_batches))
    application.add_handler(CommandHandler("add", lambda u, c: cmd_simple_reply(u, c, "Access", "Granted")))
    application.add_handler(CommandHandler("rem", lambda u, c: cmd_simple_reply(u, c, "Access", "Removed")))
    application.add_handler(CommandHandler("remall", lambda u, c: cmd_simple_reply(u, c, "Access", "All cleared")))
    application.add_handler(CommandHandler("setpromo", cmd_setpromo))
    application.add_handler(CommandHandler("ban", cmd_banuser))
    application.add_handler(CommandHandler("addfilter", cmd_addfilter))
    application.add_handler(CommandHandler("removefilter", cmd_removefilter))
    application.add_handler(CommandHandler("listfilters", cmd_listfilters))
    application.add_handler(CommandHandler("clearfilters", cmd_clearfilters))
    application.add_handler(CommandHandler("remove", cmd_add_autodel))
    application.add_handler(CommandHandler("clearlist", cmd_clearlist))
    application.add_handler(CommandHandler("telelogin", lambda u, c: cmd_simple_reply(u, c, "Telegram", "Logged in")))
    application.add_handler(CommandHandler("telelogout", lambda u, c: cmd_simple_reply(u, c, "Telegram", "Logged out")))
    application.add_handler(CommandHandler("logout", lambda u, c: cmd_simple_reply(u, c, "Session", "Logged out")))
    application.add_handler(CommandHandler("stats", cmd_stats))
    application.add_handler(CommandHandler("status", cmd_status))
    application.add_handler(CommandHandler("donate", cmd_donate))

    application.add_handler(CommandHandler("owner", cmd_owner))
    application.add_handler(CommandHandler("addadmin", cmd_addadmin))
    application.add_handler(CommandHandler("remadmin", cmd_remadmin))
    application.add_handler(CommandHandler("adminrights", cmd_adminrights))
    application.add_handler(CommandHandler("permissions", cmd_permissions))
    application.add_handler(CommandHandler("setforcejoin", cmd_setforcejoin))
    application.add_handler(CommandHandler("remforcejoin", cmd_remforcejoin))
    application.add_handler(CommandHandler("listforcejoin", cmd_listforcejoin))
    application.add_handler(CommandHandler("setstorage", cmd_setstorage))
    application.add_handler(CommandHandler("getfile", cmd_getfile))
    application.add_handler(CommandHandler("plans", cmd_plans))
    application.add_handler(CommandHandler("addplan", cmd_addplan))
    application.add_handler(CommandHandler("editplan", cmd_editplan))
    application.add_handler(CommandHandler("delplan", cmd_delplan))
    application.add_handler(CommandHandler("genredeem", cmd_genredeem))
    application.add_handler(CommandHandler("grantplan", cmd_grantplan))
    application.add_handler(CommandHandler("revokeplan", cmd_revokeplan))
    application.add_handler(CommandHandler("planusers", cmd_planusers))
    application.add_handler(CommandHandler("finduser", cmd_finduser))
    application.add_handler(CommandHandler("banmanager", cmd_banmanager))
    application.add_handler(CommandHandler("banuser", cmd_banuser))
    application.add_handler(CommandHandler("bannedusers", cmd_bannedusers))
    application.add_handler(CommandHandler("unbanuser", cmd_unbanuser))
    application.add_handler(CommandHandler("broadcast", cmd_broadcast))
    application.add_handler(CommandHandler("maintenance", cmd_maintenance))
    application.add_handler(CommandHandler("sleep", cmd_sleep))
    application.add_handler(CommandHandler("wake", cmd_wake))
    application.add_handler(CommandHandler("logs", cmd_logs))
    application.add_handler(CommandHandler("livelog", cmd_livelog))
    application.add_handler(CommandHandler("backup", cmd_backup))

    application.add_handler(PollAnswerHandler(handle_poll_answer))
    application.add_handler(CallbackQueryHandler(callback_router))
    application.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, text_and_reply_router))

    application.run_polling(drop_pending_updates=True, stop_signals=None)


if __name__ == "__main__":
    main()
