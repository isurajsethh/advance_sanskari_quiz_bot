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

from config import BOT_TOKEN, BRAND_NAME, OWNER_ID, OWNER_USERNAME, TEMP_DIR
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
    build_owner_3x3_reply_keyboard,
    build_owner_main_menu,
    build_owner_submenu,
    build_plans_keyboard,
    build_send_to_admin_keyboard,
    designer_box,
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
        msg = designer_box(
            "ACCESS RESTRICTED",
            ["Owner ने आपको Ban कर दिया है।"],
        )
        if update.callback_query:
            await update.callback_query.answer("Owner ने आपको Ban कर दिया है।", show_alert=True)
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
            buttons.append([InlineKeyboardButton(f"📢 Join {ch}", url=url)])
    buttons.append([InlineKeyboardButton("✅ Joined — Verify", callback_data="verify_force_join")])

    msg = designer_box(
        "FORCE JOIN REQUIRED",
        [
            "आगे बढ़ने के लिए सभी निर्धारित Channel / Group Join करें:",
            *[f"• {c}" for c in missing],
        ],
    )
    if update.callback_query:
        await update.callback_query.answer("पहले सभी Channel/Group Join करें!", show_alert=True)
    if update.effective_message:
        await update.effective_message.reply_text(msg, reply_markup=InlineKeyboardMarkup(buttons))
    return False


async def _send_premium_gate(update: Update, plan_key: str = "ultimate") -> None:
    state = await read_state()
    plans = state.get("plans", {})
    msg = designer_box(
        "PREMIUM ACCESS REQUIRED",
        [
            "यह बॉट केवल Premium Users के लिए है।",
            f"Premium लेने के लिए Owner से संपर्क करें: {OWNER_USERNAME}",
            "",
            "नीचे 2x2 Grid में से अपना Plan चुनें:",
        ],
    )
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
                await update.effective_message.reply_text(
                    designer_box("SLEEP MODE", ["बॉट अभी Sleep Mode में है। कृपया बाद में प्रयास करें।"])
                )
            return False
        if state.get("maintenance_mode", False) and not is_admin(state, user.id):
            if update.effective_message:
                await update.effective_message.reply_text(
                    designer_box("MAINTENANCE MODE", ["बॉट अभी Maintenance Mode में है। काम जारी है।"])
                )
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
            f"Storage: {BRAND_NAME}\n"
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


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    await _register_user(user)
    if await _check_banned(update):
        return
    if not await _check_force_join(update, context):
        return

    reply_msg = update.effective_message.reply_to_message if update.effective_message else None
    if reply_msg and reply_msg.document:
        fname = (reply_msg.document.file_name or "").lower()
        if fname.endswith((".txt", ".md", ".json")):
            state = await read_state()
            if not has_bot_access(state, user.id):
                await _send_premium_gate(update)
                return
            tg_file = await reply_msg.document.get_file()
            raw_bytes = await tg_file.download_as_bytearray()
            parsed = parse_quiz_text(raw_bytes.decode("utf-8", errors="ignore"), default_title=fname)
            if parsed["questions"]:
                await _start_live_quiz_session(update, context, parsed["title"], parsed["questions"])
                return

    state = await read_state()
    if not has_bot_access(state, user.id):
        await _send_premium_gate(update)
        return

    reply_kb = build_owner_3x3_reply_keyboard(1) if is_owner(user.id) else None
    welcome_text = designer_box(
        "ADVANCE SANSKARI QUIZ BOT",
        [
            f"स्वागत है {_display_name(user)}!",
            f"Brand: {BRAND_NAME} | Owner: {OWNER_USERNAME}",
            "• Quiz बनाएं (/create) या .txt / .md / .json फ़ाइल पर /start रिप्लाई करके खेलें।",
            "• Live Quiz, HTML Test, PDF Test Series, Redeem & Owner Controls उपलब्ध।",
        ],
    )
    await update.effective_message.reply_text(welcome_text, reply_markup=reply_kb)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    lines = [
        "/start — बॉट शुरू करें या फ़ाइल रिप्लाई से क्विज़ खेलें",
        "/redeem — रिडीम कोड से प्लान एक्टिव करें",
        "/myplan — अपना प्लान व Generated User ID देखें",
        "/create, /done, /cancel — नया क्विज़ बनाएं व सेव करें",
        "/fast, /slow, /normal, /pause, /resume, /stop — लाइव क्विज़ कंट्रोल",
        "/createhtml, /whtml, /html, /testseries, /result — HTML व PDF",
        "/owner — Owner पैनल (Owner के लिए)",
    ]
    await update.effective_message.reply_text(designer_box("HELP GUIDE", lines))


async def cmd_features(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    lines = [
        "✦ 2x2 Plans Grid (Standard, Premium, Max, Ultimate Custom Days)",
        "✦ Custom Redeem Codes + Instant Owner Alert + Expiry Reminders",
        "✦ Quiz ID Auto-Tagging + Storage Channel Save + Zero-Storage Cleanup",
        "✦ Formats: .txt, .md, .json, .html, .pdf, Polls, & Images",
        "✦ Interactive HTML Test & Multi-Mode PDF Test Series",
    ]
    await update.effective_message.reply_text(designer_box("BOT FEATURES", lines))


async def cmd_redeem(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _check_banned(update):
        return
    await _register_user(update.effective_user)
    if not await _check_force_join(update, context):
        return

    if context.args:
        code_str = context.args[0].strip().upper()
        await _process_redeem_code(update, context, code_str)
        return

    context.user_data["awaiting"] = "redeem_code"
    await update.effective_message.reply_text(
        designer_box("REDEEM CODE", ["कृपया Redeem Code डालें।"])
    )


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
            return {"ok": False, "reason": "यह Redeem Code मान्य नहीं है।"}
        if rec.get("used_by") is not None:
            return {"ok": False, "reason": "यह Redeem Code पहले ही इस्तेमाल हो चुका है।"}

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
        await update.effective_message.reply_text(
            designer_box("REDEEM FAILED", [res.get("reason", "Invalid code.")])
        )
        return

    pe = res["plan_entry"]
    u_name = _display_name(user)
    u_uname = _display_username(user)

    user_msg = designer_box(
        "PLAN ACTIVATED",
        [
            "यह Plan Active हुआ है:",
            f"• Name: {u_name}",
            f"• Username: {u_uname}",
            f"• Numerical ID: {user.id}",
            f"• User ID: {pe['generated_id']}",
            f"• Plan: {pe['plan_title']}",
            f"• Duration: {pe['duration_label']}",
            f"• Valid Till: {format_timestamp(pe['expires_at'])}",
        ],
    )
    await update.effective_message.reply_text(user_msg)

    owner_alert = designer_box(
        "REDEEM ALERT",
        [
            "एक यूज़र ने Redeem Code से Plan एक्टिव किया है:",
            f"• Name: {u_name}",
            f"• Username: {u_uname}",
            f"• Numerical ID: {user.id}",
            f"• User ID: {pe['generated_id']}",
            f"• Plan: {pe['plan_title']} ({pe['duration_label']})",
            f"• Code Used: {pe['code_used']}",
        ],
    )
    try:
        await context.bot.send_message(chat_id=OWNER_ID, text=owner_alert)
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
            designer_box(
                "OWNER STATUS",
                [
                    f"• Name: {_display_name(user)}",
                    f"• Username: {_display_username(user)}",
                    f"• Numerical ID: {user.id}",
                    "• Role: Owner (Full Access)",
                ],
            )
        )
        return

    if not active:
        await _send_premium_gate(update)
        return

    await update.effective_message.reply_text(
        designer_box(
            "MY ACTIVE PLAN",
            [
                f"• Name: {_display_name(user)}",
                f"• Username: {_display_username(user)}",
                f"• Numerical ID: {user.id}",
                f"• User ID: {active['generated_id']}",
                f"• Plan: {active['plan_title']}",
                f"• Duration: {active.get('duration_label') or format_duration(active.get('duration_seconds', 0))}",
                f"• Expires On: {format_timestamp(active['expires_at'])}",
            ],
        )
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
                designer_box(
                    f"QUIZ INFO | {qid}",
                    [
                        f"• Title: {q_obj.get('title')}",
                        f"• Questions: {len(q_obj.get('questions', []))}",
                        f"• Storage Msg ID: {q_obj.get('storage_msg_id') or 'Pending'}",
                        f"• Expiry: {format_timestamp(q_obj.get('expires_at', 0)) if q_obj.get('expires_at') else 'No Expiry'}",
                    ],
                )
            )
            return
    await update.effective_message.reply_text(
        designer_box(
            "BOT INFO",
            [
                "• Bot: Advance Sanskari Quiz Bot",
                f"• Brand: {BRAND_NAME}",
                f"• Owner: {OWNER_USERNAME}",
                f"• Total Saved Quizzes: {len(state.get('quizzes', {}))}",
            ],
        )
    )


async def cmd_leaders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    chat_id = update.effective_chat.id
    lb = context.bot_data.get("last_leaderboard", {}).get(chat_id)
    if not lb:
        await update.effective_message.reply_text(
            designer_box("LEADERBOARD", ["अभी इस चैट के लिए कोई क्विज़ लीडरबोर्ड उपलब्ध नहीं है।"])
        )
        return
    lines = [f"#{i+1} | {row['name']} | ✓{row['correct']} ✗{row['wrong']} | Score:{row['score']} | {row['pct']}%" for i, row in enumerate(lb[:10])]
    await update.effective_message.reply_text(designer_box("TOP LEADERBOARD", lines))


async def cmd_submit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    content = " ".join(context.args).strip()
    if not content and update.effective_message.reply_to_message:
        content = update.effective_message.reply_to_message.text or "[Attachment Submitted]"
    if not content:
        await update.effective_message.reply_text(
            designer_box("SUBMIT ASSIGNMENT", ["कृपया `/submit <उत्तर या विवरण>` लिखें या किसी मैसेज पर रिप्लाई करें।"])
        )
        return
    record_log(f"Submission from {update.effective_user.id}: {content[:80]}")
    await update.effective_message.reply_text(
        designer_box("SUBMITTED", [f"आपका सबमिशन {BRAND_NAME} सिस्टम में दर्ज हो गया है।"])
    )


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    lang = context.user_data.get("lang", "HI/EN")
    await update.effective_message.reply_text(
        designer_box(
            "USER SETTINGS",
            [
                f"• Language Preference: {lang}",
                f"• Brand: {BRAND_NAME}",
                "भाषा बदलने के लिए `/lang hi` या `/lang en` उपयोग करें।",
            ],
        )
    )


async def cmd_create(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    user = update.effective_user
    state = await read_state()
    if not has_admin_right(state, user.id, "quiz_create"):
        await update.effective_message.reply_text(designer_box("PERMISSION DENIED", ["Quiz बनाने की अनुमति नहीं है।"]))
        return

    title = " ".join(context.args).strip() or f"{BRAND_NAME} Quiz"
    context.user_data["quiz_draft"] = {"title": title, "questions": []}
    await update.effective_message.reply_text(
        designer_box(
            "QUIZ BUILDER STARTED",
            [
                f"Title: {title}",
                "अब प्रश्न/विकल्प/उत्तर वाला टेक्स्ट या .txt / .md / .json फ़ाइल भेजें।",
                "पूरा होने पर `/done` और रद्द करने के लिए `/cancel` भेजें।",
            ],
        )
    )


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    draft = context.user_data.get("quiz_draft")
    if not draft or not draft.get("questions"):
        await update.effective_message.reply_text(
            designer_box("NO QUESTIONS", ["सेव करने के लिए कम से कम 1 प्रश्न जोड़ें या फ़ाइल भेजें।"])
        )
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
    msg_id = await _save_quiz_to_storage(context, saved)
    if msg_id:
        await mutate_state(lambda st: st["quizzes"][saved["quiz_id"]].update({"storage_msg_id": msg_id}))

    await update.effective_message.reply_text(
        designer_box(
            "QUIZ SAVED",
            [
                f"• Quiz ID: {saved['quiz_id']}",
                f"• Title: {saved['title']}",
                f"• Total Questions: {len(saved['questions'])}",
                f"• Storage Channel Sync: {'Saved ✅' if msg_id else 'Set /setstorage for channel save'}",
            ],
        )
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    context.user_data.pop("quiz_draft", None)
    context.user_data.pop("awaiting", None)
    await update.effective_message.reply_text(
        designer_box("CANCELLED", ["वर्तमान प्रक्रिया रद्द कर दी गई है।"])
    )


async def cmd_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if not context.args:
        await update.effective_message.reply_text(designer_box("EDIT QUIZ", ["उपयोग: `/edit <Quiz_ID>`"]))
        return
    qid = context.args[0].strip().upper()
    state = await read_state()
    q_obj = state.get("quizzes", {}).get(qid)
    if not q_obj:
        await update.effective_message.reply_text(designer_box("NOT FOUND", [f"Quiz ID `{qid}` नहीं मिली।"]))
        return
    context.user_data["editing_quiz_id"] = qid
    await update.effective_message.reply_text(
        designer_box(
            f"EDITING {qid}",
            [
                f"Current Title: {q_obj.get('title')}",
                "नया Title भेजें या नया प्रश्न टेक्स्ट भेजकर अपडेट करें। रोकने के लिए `/stopedit` भेजें।",
            ],
        )
    )


async def cmd_stopedit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    context.user_data.pop("editing_quiz_id", None)
    await update.effective_message.reply_text(designer_box("EDIT STOPPED", ["Edit mode बंद कर दिया गया।"]))


async def cmd_del(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if not context.args:
        await update.effective_message.reply_text(designer_box("DELETE QUIZ", ["उपयोग: `/del <Quiz_ID>`"]))
        return
    qid = context.args[0].strip().upper()
    existed = await mutate_state(lambda st: st.get("quizzes", {}).pop(qid, None) is not None)
    await update.effective_message.reply_text(
        designer_box("DELETE QUIZ", [f"Quiz `{qid}` हटा दी गई।" if existed else f"Quiz `{qid}` नहीं मिली।"])
    )


async def cmd_clone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if not context.args:
        await update.effective_message.reply_text(designer_box("CLONE QUIZ", ["उपयोग: `/clone <Quiz_ID>`"]))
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
    if not new_qid:
        await update.effective_message.reply_text(designer_box("CLONE FAILED", [f"`{src_id}` नहीं मिली।"]))
        return
    await update.effective_message.reply_text(designer_box("QUIZ CLONED", [f"New Quiz ID: `{new_qid}`"]))


async def cmd_myquizzes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    term = " ".join(context.args).strip().lower()
    quizzes = list(state.get("quizzes", {}).values())
    if term:
        quizzes = [q for q in quizzes if term in q.get("title", "").lower() or term in q.get("quiz_id", "").lower()]
    if not quizzes:
        await update.effective_message.reply_text(designer_box("MY QUIZZES", ["कोई क्विज़ नहीं मिली।"]))
        return
    lines = [f"• `{q['quiz_id']}` — {q['title']} ({len(q.get('questions', []))} Qs)" for q in quizzes[-15:]]
    await update.effective_message.reply_text(designer_box("SAVED QUIZZES", lines))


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
            await update.effective_message.reply_text(designer_box("IMPORT FAILED", ["फ़ाइल में वैध प्रश्न नहीं मिले।"]))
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
            designer_box(
                "QUIZ IMPORTED",
                [
                    f"• Quiz ID: `{saved['quiz_id']}`",
                    f"• Title: {saved['title']}",
                    f"• Questions: {len(saved['questions'])}",
                ],
            )
        )
        return

    await update.effective_message.reply_text(
        designer_box("IMPORT QUIZ", [".txt, .md, या .json फ़ाइल पर रिप्लाई करके `/import` भेजें।"])
    )


async def cmd_duplicate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_clone(update, context)


async def cmd_expiry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text(
            designer_box("SET EXPIRY", ["उपयोग: `/expiry <Quiz_ID> <days|clear>`"])
        )
        return
    qid = context.args[0].strip().upper()
    val = context.args[1].strip().lower()

    def _op(st: Dict[str, Any]) -> bool:
        q = st.get("quizzes", {}).get(qid)
        if not q:
            return False
        if val == "clear":
            q["expires_at"] = 0
        else:
            days = max(1, int(val))
            q["expires_at"] = int(time.time()) + days * 86400
        return True

    ok = await mutate_state(_op)
    await update.effective_message.reply_text(
        designer_box("EXPIRY UPDATED", [f"Quiz `{qid}` expiry updated." if ok else f"Quiz `{qid}` not found."])
    )


def _format_live_leaderboard(scores: Dict[int, Dict[str, Any]], total_qs: int) -> List[Dict[str, Any]]:
    rows = []
    for uid, s in scores.items():
        correct = int(s.get("correct", 0))
        wrong = int(s.get("wrong", 0))
        score = float(s.get("score", correct))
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
    if chosen == correct_opt:
        st["correct"] = int(st.get("correct", 0)) + 1
        st["score"] = float(st.get("score", 0.0)) + 1.0
    elif chosen >= 0:
        st["wrong"] = int(st.get("wrong", 0)) + 1


async def _start_live_quiz_session(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    title: str,
    questions: List[Dict[str, Any]],
    timer_per_q: int = 20,
) -> None:
    chat_id = update.effective_chat.id
    sessions = context.bot_data.setdefault("live_sessions", {})
    sessions[chat_id] = {
        "title": title,
        "questions": questions,
        "index": 0,
        "delay": max(5, int(timer_per_q)),
        "paused": False,
        "scores": {},
        "active": True,
    }
    start_banner = (
        f"Starting now - good luck!\n"
        f"Timer: {max(5, int(timer_per_q))}s per question | Correct mark: +1.0 | Negative: None\n"
        f"{BRAND_NAME} | Quiz: {title} ({len(questions)} Qs)"
    )
    await update.effective_message.reply_text(start_banner)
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

        final_sess = sessions.get(chat_id)
        if final_sess:
            await context.bot.send_message(chat_id=chat_id, text="Calculating results...")
            lb_rows = _format_live_leaderboard(final_sess.get("scores", {}), len(final_sess.get("questions", [])))
            context.bot_data.setdefault("last_leaderboard", {})[chat_id] = lb_rows
            top_lines = [
                f"#{i+1} | {r['name']} | ✓{r['correct']} ✗{r['wrong']} | Score:{r['score']} | {r['pct']}%"
                for i, r in enumerate(lb_rows[:10])
            ] or ["कोई response दर्ज नहीं हुआ।"]
            await context.bot.send_message(
                chat_id=chat_id,
                text=designer_box(
                    "QUIZ COMPLETED!",
                    [
                        f"Quiz: {final_sess.get('title', 'Quiz')}",
                        f"Brand: {BRAND_NAME}",
                        "",
                        *top_lines,
                    ],
                ),
            )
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
    await update.effective_message.reply_text(designer_box("QUIZ PACE", [f"Pace set to {label} ({seconds}s)."]))


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    sess = context.bot_data.get("live_sessions", {}).get(update.effective_chat.id)
    if sess:
        sess["paused"] = True
    await update.effective_message.reply_text(designer_box("QUIZ PAUSED", ["क्विज़ Pause कर दी गई है। `/resume` से आगे बढ़ाएं।"]))


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    sess = context.bot_data.get("live_sessions", {}).get(update.effective_chat.id)
    if sess:
        sess["paused"] = False
    await update.effective_message.reply_text(designer_box("QUIZ RESUMED", ["क्विज़ फिर से शुरू हो गई है।"]))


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
    top_lines = [
        f"#{i+1} | {r['name']} | ✓{r['correct']} ✗{r['wrong']} | Score:{r['score']} | {r['pct']}%"
        for i, r in enumerate(lb_rows[:10])
    ] or ["कोई response दर्ज नहीं हुआ।"]
    await update.effective_message.reply_text(
        designer_box(
            "QUIZ COMPLETED!",
            [
                f"Quiz: {(sess or {}).get('title', 'Quiz')} (Stopped)",
                f"Brand: {BRAND_NAME}",
                "",
                *top_lines,
                "Temp storage clean हो रहा है और bot auto-restart होगा।",
            ],
        )
    )
    await trigger_clean_restart(reason=f"Manual /stop in chat {chat_id}", delay_seconds=1.0)


async def cmd_pollquiz(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    qid = context.args[0].strip().upper() if context.args else ""
    state = await read_state()
    quizzes = list(state.get("quizzes", {}).values())
    q_obj = state.get("quizzes", {}).get(qid) if qid else (quizzes[-1] if quizzes else None)
    if not q_obj or not q_obj.get("questions"):
        await update.effective_message.reply_text(designer_box("POLL QUIZ", ["चलाने के लिए कोई क्विज़ नहीं मिली।"]))
        return
    await _start_live_quiz_session(update, context, q_obj["title"], q_obj["questions"])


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
        await update.effective_message.reply_text(
            designer_box("POLL TO TXT", ["किसी Telegram Poll मैसेज पर रिप्लाई करके `/poll2txt` भेजें।"])
        )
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
        await update.effective_message.reply_text(designer_box("CREATE HTML", ["पहले कोई क्विज़ बनाएं या `/createhtml <Quiz_ID>` भेजें।"]))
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
                caption=f"{BRAND_NAME} Interactive HTML Test - {q_obj['quiz_id']}",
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
        designer_box("HTML REPORT TOGGLE", [f"Auto HTML Report: {'ON ✅' if not cur else 'OFF ❌'}"])
    )


async def cmd_testseries(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    quizzes = list(state.get("quizzes", {}).values())
    if not quizzes:
        await update.effective_message.reply_text(designer_box("PDF TEST SERIES", ["PDF बनाने के लिए कोई क्विज़ उपलब्ध नहीं है।"]))
        return

    args = context.args or []
    mode = "normal"
    sol_disp = "end"
    shuffle_opt = False
    chosen_qs: List[Dict[str, Any]] = []
    chosen_ids: List[str] = []

    for a in args:
        al = a.lower()
        if al in ("inline", "keyonly", "highlight", "normal"):
            mode = al
        elif al.startswith("mode="):
            mode = al.split("=", 1)[1].strip()
        elif al.startswith("solution_display="):
            sol_disp = al.split("=", 1)[1].strip()
        elif al == "shuffle":
            shuffle_opt = True
        elif a.upper() in state.get("quizzes", {}):
            q_item = state["quizzes"][a.upper()]
            chosen_ids.append(q_item["quiz_id"])
            chosen_qs.extend(q_item.get("questions", []))

    if not chosen_qs:
        latest = quizzes[-1]
        chosen_ids = [latest["quiz_id"]]
        chosen_qs = latest.get("questions", [])

    id_part = "_".join(chosen_ids[:3])
    title_part = ", ".join(chosen_ids)
    stem = f"{BRAND_NAME.replace('.', '_')}_{id_part}_{int(time.time())}"
    pdf_path = build_pdf_test_series(
        file_stem=stem,
        title=f"Test Series ({title_part})",
        questions=chosen_qs,
        mode=mode,
        solution_display=sol_disp,
        watermark=BRAND_NAME,
        shuffle_options=shuffle_opt,
    )
    try:
        with open(pdf_path, "rb") as f:
            await update.effective_message.reply_document(
                document=f,
                filename=pdf_path.name,
                caption=f"{BRAND_NAME} PDF Test Series ({mode}) - Temp cleaned automatically.",
            )
    finally:
        cleanup_temp_dir(keep_dir=True)


async def cmd_result(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_testseries(update, context)


async def cmd_simple_reply(update: Update, context: ContextTypes.DEFAULT_TYPE, title: str, detail: str) -> None:
    if not await _ensure_access(update, context):
        return
    if context.args:
        detail = f"{detail} | Input: {' '.join(context.args)}"
    await update.effective_message.reply_text(designer_box(title, [detail]))


async def cmd_batch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    if not context.args:
        await update.effective_message.reply_text(designer_box("BATCH", ["उपयोग: `/batch <name> <quiz_id1,quiz_id2>`"]))
        return
    bname = context.args[0].strip()
    qids = [x.strip().upper() for x in " ".join(context.args[1:]).split(",") if x.strip()]
    await mutate_state(lambda st: st.setdefault("batches", {}).update({bname: {"name": bname, "quiz_ids": qids}}))
    await update.effective_message.reply_text(designer_box("BATCH SAVED", [f"Batch `{bname}` saved with {len(qids)} quizzes."]))


async def cmd_batches(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    batches = state.get("batches", {})
    if not batches:
        await update.effective_message.reply_text(designer_box("BATCHES", ["कोई Batch नहीं बना है।"]))
        return
    lines = [f"• {k}: {', '.join(v.get('quiz_ids', []))}" for k, v in batches.items()]
    await update.effective_message.reply_text(designer_box("ALL BATCHES", lines))


async def cmd_setpromo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    promo = " ".join(context.args).strip()
    if not promo:
        await update.effective_message.reply_text(designer_box("SET PROMO", ["उपयोग: `/setpromo <मैसेज>`"]))
        return
    await mutate_state(lambda st: st.update({"promo_message": promo}))
    await update.effective_message.reply_text(designer_box("PROMO UPDATED", [promo]))


async def cmd_addfilter(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    word = " ".join(context.args).strip().lower()
    if not word:
        await update.effective_message.reply_text(designer_box("ADD FILTER", ["उपयोग: `/addfilter <word>`"]))
        return
    await mutate_state(lambda st: st.setdefault("filters", []).append(word) if word not in st.get("filters", []) else None)
    await update.effective_message.reply_text(designer_box("FILTER ADDED", [f"Word `{word}` added."]))


async def cmd_removefilter(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    word = " ".join(context.args).strip().lower()
    await mutate_state(lambda st: st["filters"].remove(word) if word in st.get("filters", []) else None)
    await update.effective_message.reply_text(designer_box("FILTER REMOVED", [f"Word `{word}` removed."]))


async def cmd_listfilters(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    fl = state.get("filters", [])
    await update.effective_message.reply_text(designer_box("FILTERS", [", ".join(fl) if fl else "No filters set."]))


async def cmd_clearfilters(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    await mutate_state(lambda st: st.update({"filters": []}))
    await update.effective_message.reply_text(designer_box("FILTERS CLEARED", ["सभी filters हटा दिए गए।"]))


async def cmd_add_autodel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    word = " ".join(context.args).strip().lower()
    if word:
        await mutate_state(lambda st: st.setdefault("auto_delete_words", []).append(word) if word not in st.get("auto_delete_words", []) else None)
    await update.effective_message.reply_text(designer_box("AUTO-DELETE WORD", [f"Updated word: `{word}`"]))


async def cmd_clearlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    await mutate_state(lambda st: st.update({"auto_delete_words": []}))
    await update.effective_message.reply_text(designer_box("AUTO-DELETE CLEARED", ["List cleared."]))


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    await update.effective_message.reply_text(
        designer_box(
            f"{BRAND_NAME} STATS",
            [
                f"• Known Users: {len(state.get('known_users', {}))}",
                f"• Active/Saved Plans: {len(state.get('user_plans', {}))}",
                f"• Banned Users: {len(state.get('banned_users', {}))}",
                f"• Saved Quizzes: {len(state.get('quizzes', {}))}",
                f"• Admins: {len(state.get('admins', {}))}",
            ],
        )
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context):
        return
    state = await read_state()
    await update.effective_message.reply_text(
        designer_box(
            "SYSTEM STATUS",
            [
                f"• Brand: {BRAND_NAME}",
                f"• Permissions: {state.get('permission_mode', 'owner_admin')}",
                f"• Force Join Mode: {state.get('force_join_mode', 'all')}",
                f"• Maintenance: {'ON' if state.get('maintenance_mode') else 'OFF'}",
                f"• Sleep Mode: {'ON' if state.get('sleep_mode') else 'OFF'}",
            ],
        )
    )


async def cmd_donate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _ensure_access(update, context, allow_free_help=True):
        return
    await update.effective_message.reply_text(
        designer_box(
            f"SUPPORT {BRAND_NAME}",
            [f"सपोर्ट या कस्टम प्लान के लिए Owner से संपर्क करें: {OWNER_USERNAME}"],
        )
    )


async def _require_owner(update: Update) -> bool:
    user = update.effective_user
    if not user or not is_owner(user.id):
        if update.effective_message:
            await update.effective_message.reply_text(
                designer_box("OWNER ONLY", ["यह सुविधा केवल Owner के लिए आरक्षित है।"])
            )
        return False
    return True


async def cmd_owner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    await update.effective_message.reply_text(
        designer_box(
            f"OWNER CONTROL PANEL | {BRAND_NAME}",
            [
                f"Owner: {OWNER_USERNAME} | Lock: owner_admin",
                "नीचे किसी भी सेक्शन पर क्लिक करके सब-बटन खोलें:",
            ],
        ),
        reply_markup=build_owner_main_menu(),
    )


async def cmd_addadmin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text(designer_box("ADD ADMIN", ["उपयोग: `/addadmin <numerical_user_id>`"]))
        return
    uid = int(context.args[0])
    await mutate_state(
        lambda st: st.setdefault("admins", {}).update({
            str(uid): {"user_id": uid, "rights": list(ALL_ADMIN_RIGHTS), "added_at": int(time.time())}
        })
    )
    await update.effective_message.reply_text(designer_box("ADMIN ADDED", [f"User `{uid}` को Admin बना दिया गया (Rights: all)।"]))


async def cmd_remadmin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text(designer_box("REMOVE ADMIN", ["उपयोग: `/remadmin <numerical_user_id>`"]))
        return
    uid = context.args[0].strip()
    await mutate_state(lambda st: st.get("admins", {}).pop(uid, None))
    await update.effective_message.reply_text(designer_box("ADMIN REMOVED", [f"User `{uid}` को Admin सूची से हटा दिया गया।"]))


async def cmd_adminrights(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if len(context.args) < 2 or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text(
            designer_box("ADMIN RIGHTS", ["उपयोग: `/adminrights <user_id> <all|quiz_create,quiz_run,...>`"])
        )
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
    await update.effective_message.reply_text(
        designer_box("ADMIN RIGHTS", [f"User `{uid}` rights updated: {', '.join(rights)}" if ok else f"User `{uid}` is not an admin."])
    )


async def cmd_permissions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    await update.effective_message.reply_text(
        designer_box(
            "PERMISSIONS",
            [
                f"• Access Lock: {state.get('permission_mode', 'owner_admin')}",
                f"• Admin Rights Mode: {state.get('admin_rights_mode', 'all')}",
                f"• Force Join: {state.get('force_join_mode', 'all')}",
            ],
        )
    )


async def cmd_setforcejoin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text(
            designer_box("SET FORCE JOIN", ["उपयोग: `/setforcejoin @channel1 @channel2`"])
        )
        return
    chats = [c.strip() for c in context.args if c.strip()]
    await mutate_state(lambda st: st.update({"force_join_chats": chats, "force_join_mode": "all"}))
    await update.effective_message.reply_text(
        designer_box("FORCE JOIN SET", [f"Active Force Join ({len(chats)}): {', '.join(chats)}"])
    )


async def cmd_remforcejoin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text(designer_box("REMOVE FORCE JOIN", ["उपयोग: `/remforcejoin @channel`"]))
        return
    target = context.args[0].strip()
    await mutate_state(
        lambda st: st.update({"force_join_chats": [c for c in st.get("force_join_chats", []) if c != target]})
    )
    await update.effective_message.reply_text(designer_box("FORCE JOIN REMOVED", [f"Removed `{target}`"]))


async def cmd_listforcejoin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    chats = state.get("force_join_chats", [])
    await update.effective_message.reply_text(
        designer_box("FORCE JOIN LIST", [", ".join(chats) if chats else "कोई Force Join चैनल सेट नहीं है।"])
    )


async def cmd_setstorage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text(designer_box("SET STORAGE", ["उपयोग: `/setstorage <-100xxxxxxxxxx>`"]))
        return
    ch_id = int(context.args[0])
    await mutate_state(lambda st: st.update({"storage_channel_id": ch_id}))
    await update.effective_message.reply_text(designer_box("STORAGE SET", [f"Storage Channel ID: `{ch_id}`"]))


async def cmd_getfile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text(designer_box("GET QUIZ FILE", ["उपयोग: `/getfile <Quiz_ID>`"]))
        return
    qid = context.args[0].strip().upper()
    state = await read_state()
    q_obj = state.get("quizzes", {}).get(qid)
    if not q_obj:
        await update.effective_message.reply_text(designer_box("NOT FOUND", [f"Quiz `{qid}` नहीं मिली।"]))
        return
    fp = TEMP_DIR / f"{qid}.json"
    fp.write_text(json.dumps(q_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        with open(fp, "rb") as f:
            await update.effective_message.reply_document(document=f, filename=fp.name, caption=f"{BRAND_NAME} — {qid}")
    finally:
        fp.unlink(missing_ok=True)


async def cmd_plans(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    plans = state.get("plans", {})
    lines = [
        f"• {p.get('title')} (`{k}`): {p.get('duration_label')} | {p.get('price_label')}"
        for k, p in plans.items()
    ]
    await update.effective_message.reply_text(
        designer_box("2x2 PLANS MANAGER", lines),
        reply_markup=build_plans_keyboard(plans),
    )


async def cmd_addplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if len(context.args) < 3:
        await update.effective_message.reply_text(
            designer_box("ADD PLAN", ["उपयोग: `/addplan <key> <days> <Title>`"])
        )
        return
    key = context.args[0].strip().lower()
    days = max(1, int(context.args[1]))
    title = " ".join(context.args[2:]).strip()
    await mutate_state(
        lambda st: st.setdefault("plans", {}).update({
            key: {
                "key": key,
                "title": title,
                "duration_label": f"{days} दिन",
                "duration_seconds": days * 86400,
                "reminder_seconds": 172800 if days > 1 else 7200,
                "price_label": "Custom",
                "description": title,
                "is_custom_days": False,
            }
        })
    )
    await update.effective_message.reply_text(designer_box("PLAN ADDED", [f"Plan `{key}` ({title}, {days} दिन) saved."]))


async def cmd_editplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_addplan(update, context)


async def cmd_delplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text(designer_box("DEL PLAN", ["उपयोग: `/delplan <key>`"]))
        return
    key = context.args[0].strip().lower()
    await mutate_state(lambda st: st.get("plans", {}).pop(key, None))
    await update.effective_message.reply_text(designer_box("PLAN DELETED", [f"Plan `{key}` removed."]))


async def cmd_genredeem(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    plan_key = context.args[0].strip().lower() if len(context.args) >= 1 else "ultimate"
    days = max(1, int(context.args[1])) if len(context.args) >= 2 and context.args[1].isdigit() else 1
    custom_code = context.args[2].strip().upper() if len(context.args) >= 3 else ""

    def _op(st: Dict[str, Any]) -> Dict[str, Any]:
        rand_part = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
        code = custom_code or f"MR-{plan_key[:3].upper()}-{days}D-{rand_part}"
        dur_sec = days * 86400
        st.setdefault("redeem_codes", {})[code] = {
            "code": code,
            "plan_key": plan_key,
            "duration_seconds": dur_sec,
            "duration_label": f"{days} दिन",
            "created_at": int(time.time()),
            "used_by": None,
            "used_at": None,
        }
        return {"code": code, "plan_key": plan_key, "days": days}

    res = await mutate_state(_op)
    await update.effective_message.reply_text(
        designer_box(
            "REDEEM CODE GENERATED",
            [
                f"• Code: `{res['code']}`",
                f"• Plan: {res['plan_key'].title()}",
                f"• Duration: {res['days']} दिन",
            ],
        )
    )


async def cmd_grantplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if len(context.args) < 3 or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text(
            designer_box("GRANT PLAN", ["उपयोग: `/grantplan <numerical_user_id> <plan_key> <days>`"])
        )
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
            "duration_label": f"{days} दिन",
            "reminder_seconds": 172800 if days > 1 else 7200,
            "reminded": False,
            "code_used": "DIRECT_GRANT",
            "activated_at": now,
        }
        st.setdefault("user_plans", {})[str(uid)] = entry
        return entry

    entry = await mutate_state(_op)
    await update.effective_message.reply_text(
        designer_box(
            "PLAN GRANTED",
            [
                f"• Numerical ID: {uid}",
                f"• User ID: {entry['generated_id']}",
                f"• Plan: {entry['plan_title']} ({days} दिन)",
            ],
        )
    )


async def cmd_revokeplan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if not context.args:
        await update.effective_message.reply_text(designer_box("REVOKE PLAN", ["उपयोग: `/revokeplan <user_id>`"]))
        return
    uid = context.args[0].strip()
    await mutate_state(lambda st: st.get("user_plans", {}).pop(uid, None))
    await update.effective_message.reply_text(designer_box("PLAN REVOKED", [f"Plan revoked for `{uid}`"]))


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
    await update.effective_message.reply_text(
        designer_box("PLAN USERS", ["किस Plan के users की list देखनी है, चुनें:"]),
        reply_markup=kb,
    )


async def cmd_finduser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if context.args:
        await _show_find_user_card(update, context.args[0].strip())
        return
    context.user_data["awaiting"] = "find_user_id"
    await update.effective_message.reply_text(designer_box("SEARCH BY USER ID", ["User ID डालें।"]))


async def _show_find_user_card(update: Update, query_id: str) -> None:
    state = await read_state()
    info = resolve_user_by_any_id(state, query_id)
    if not info:
        await update.effective_message.reply_text(
            designer_box("FIND USER", [f"ID `{query_id}` के लिए कोई user नहीं मिला।"])
        )
        return
    uid = info["user_id"]
    action_btn = (
        InlineKeyboardButton("🔓 Unban This User", callback_data=f"do_unban:{uid}")
        if info["is_banned"]
        else InlineKeyboardButton("🚫 Ban This User", callback_data=f"do_ban:{uid}")
    )
    msg = designer_box(
        "FIND USER",
        [
            f"• User ID: {info['generated_id']}",
            f"• Name: {info['name']}",
            f"• Username: {info['username']}",
            f"• Numerical ID: {uid}",
            f"• Status: {'Banned' if info['is_banned'] else 'Active'}",
        ],
    )
    await update.effective_message.reply_text(msg, reply_markup=InlineKeyboardMarkup([[action_btn]]))


async def cmd_banmanager(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🚫 Ban User", callback_data="ban_mgr:prompt_ban"),
            InlineKeyboardButton("📋 Banned Users", callback_data="ban_mgr:list"),
        ]
    ])
    await update.effective_message.reply_text(
        designer_box("BAN USER MANAGER", ["विकल्प चुनें:"]),
        reply_markup=kb,
    )


async def cmd_banuser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if context.args:
        await _execute_ban_user(update, context, context.args[0].strip())
        return
    context.user_data["awaiting"] = "ban_user_id"
    await update.effective_message.reply_text(designer_box("BAN USER", ["जिस User को Ban करना है उसकी User ID डालें।"]))


async def _execute_ban_user(update: Update, context: ContextTypes.DEFAULT_TYPE, target_id: str) -> None:
    state = await read_state()
    resolved = resolve_user_by_any_id(state, target_id)
    uid = resolved["user_id"] if resolved else (int(target_id) if target_id.lstrip("-").isdigit() else None)
    if not uid:
        await update.effective_message.reply_text(designer_box("BAN FAILED", [f"मान्य User ID नहीं मिली: `{target_id}`"]))
        return
    if is_owner(uid):
        await update.effective_message.reply_text(designer_box("BAN BLOCKED", ["Owner को Ban नहीं किया जा सकता।"]))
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

    owner_msg = designer_box(
        "USER BANNED",
        [
            f"• Name: {name}",
            f"• Username: {uname}",
            f"• Numerical ID: {uid}",
            f"• User ID: {gen_id}",
        ],
    )
    if update.effective_message:
        await update.effective_message.reply_text(owner_msg)

    try:
        await context.bot.send_message(
            chat_id=uid,
            text=designer_box("BANNED BY OWNER", ["Owner ने आपको Ban कर दिया है।"]),
        )
    except Exception:
        pass


async def cmd_bannedusers(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    banned = list(state.get("banned_users", {}).values())
    if not banned:
        await update.effective_message.reply_text(designer_box("BANNED USERS", ["कोई user ban नहीं है।"]))
        return
    lines = [
        f"• Num ID: {b['user_id']} | User ID: {b.get('generated_id', '-')} | {b.get('name', '-')} ({b.get('username', 'None')})"
        for b in banned
    ]
    await update.effective_message.reply_text(designer_box("BANNED USERS LIST", lines))


async def cmd_unbanuser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    if context.args:
        await _execute_unban_user(update, context, context.args[0].strip())
        return
    context.user_data["awaiting"] = "unban_search_id"
    await update.effective_message.reply_text(designer_box("UNBAN USER SEARCH", ["Unban करने के लिए User ID डालें।"]))


async def _execute_unban_user(update: Update, context: ContextTypes.DEFAULT_TYPE, target_id: str) -> None:
    state = await read_state()
    resolved = resolve_user_by_any_id(state, target_id)
    uid = resolved["user_id"] if resolved else (int(target_id) if target_id.lstrip("-").isdigit() else None)
    if not uid:
        await update.effective_message.reply_text(designer_box("UNBAN FAILED", [f"User ID `{target_id}` नहीं मिली।"]))
        return

    removed = await mutate_state(lambda st: st.get("banned_users", {}).pop(str(uid), None))
    if not removed:
        await update.effective_message.reply_text(designer_box("NOT BANNED", [f"User `{uid}` ban list में नहीं है।"]))
        return

    msg = designer_box(
        "USER UNBANNED",
        [
            f"• Name: {removed.get('name', '-')}",
            f"• Username: {removed.get('username', 'None')}",
            f"• Numerical ID: {uid}",
            f"• User ID: {removed.get('generated_id', '-')}",
        ],
    )
    if update.effective_message:
        await update.effective_message.reply_text(msg)

    try:
        await context.bot.send_message(
            chat_id=uid,
            text=designer_box("UNBANNED", ["Owner ने आपको Unban कर दिया है। अब आप बॉट का उपयोग कर सकते हैं।"]),
        )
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
        await update.effective_message.reply_text(designer_box("BROADCAST", ["सभी users को भेजने के लिए Broadcast मैसेज लिखें।"]))
        return
    await _run_broadcast(update, context, text)


async def _run_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    state = await read_state()
    uids = list(state.get("known_users", {}).keys())
    sent_ok = 0
    payload = designer_box(f"{BRAND_NAME} ANNOUNCEMENT", [text])
    for uid_s in uids:
        try:
            await context.bot.send_message(chat_id=int(uid_s), text=payload)
            sent_ok += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await update.effective_message.reply_text(
        designer_box("BROADCAST COMPLETE", [f"Delivered to {sent_ok}/{len(uids)} users."])
    )


async def cmd_maintenance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    new_val = await mutate_state(lambda st: st.update({"maintenance_mode": not bool(st.get("maintenance_mode", False))}) or st["maintenance_mode"])
    await update.effective_message.reply_text(
        designer_box("MAINTENANCE MODE", [f"Maintenance Mode is now: {'ON ✅' if new_val else 'OFF ❌'}"])
    )


async def cmd_sleep(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    await mutate_state(lambda st: st.update({"sleep_mode": True}))
    await update.effective_message.reply_text(designer_box("SLEEP MODE", ["Bot Sleep Mode में चला गया है। `/wake` से जगाएं।"]))


async def cmd_wake(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    await mutate_state(lambda st: st.update({"sleep_mode": False}))
    await update.effective_message.reply_text(designer_box("WAKE UP", ["Bot Sleep Mode से बाहर आ गया है और active है।"]))


async def cmd_logs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    limit = int(context.args[0]) if context.args and context.args[0].isdigit() else 25
    await update.effective_message.reply_text(designer_box("RECENT LOGS", [get_logs(limit=limit)[-3200:]]))


async def cmd_livelog(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    await update.effective_message.reply_text(designer_box("LIVE LOG", [get_logs(limit=40)[-3200:]]))


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_owner(update):
        return
    state = await read_state()
    fp = TEMP_DIR / f"backup_{BRAND_NAME.replace('.', '_')}_{int(time.time())}.json"
    fp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        with open(fp, "rb") as f:
            await update.effective_message.reply_document(document=f, filename=fp.name, caption=f"{BRAND_NAME} State Backup")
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

    if data == "verify_force_join":
        if await _check_force_join(update, context):
            await query.message.reply_text(
                designer_box("VERIFIED", [f"सभी Channels/Groups join हो चुके हैं! {BRAND_NAME} में स्वागत है।"])
            )
        return

    if data.startswith("plan_select:"):
        plan_key = data.split(":", 1)[1]
        state = await read_state()
        p_info = state.get("plans", {}).get(plan_key, {})
        if plan_key == "ultimate" or p_info.get("is_custom_days"):
            context.user_data["awaiting"] = "ultimate_days"
            context.user_data["selected_plan_key"] = plan_key
            await query.message.reply_text(
                designer_box("ULTIMATE PLAN", ["आप कितने दिन का प्लान लेना चाहते हैं?"])
            )
        else:
            days = max(1, int(p_info.get("duration_seconds", 86400)) // 86400)
            summary = designer_box(
                f"{p_info.get('title', plan_key.title()).upper()} SELECTED",
                [
                    f"• Name: {_display_name(user)}",
                    f"• Username: {_display_username(user)}",
                    f"• Numerical ID: {user.id}",
                    f"• Selected Plan: {p_info.get('title', plan_key.title())}",
                    f"• Duration: {days} दिन ({p_info.get('price_label', 'Custom')})",
                ],
            )
            await query.message.reply_text(summary, reply_markup=build_send_to_admin_keyboard(plan_key, days))
        return

    if data.startswith("send_admin:"):
        parts = data.split(":")
        plan_key = parts[1] if len(parts) > 1 else "ultimate"
        days = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        state = await read_state()
        p_title = state.get("plans", {}).get(plan_key, {}).get("title", "Ultimate Plan")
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

        admin_alert = designer_box(
            "NEW PLAN REQUEST",
            [
                "यूज़र ने Plan Request भेजी है:",
                f"• Name: {req_entry['name']}",
                f"• Username: {req_entry['username']}",
                f"• Numerical ID: {user.id}",
                f"• Plan: {p_title}",
                f"• Requested Days: {days} दिन",
                f"Custom Code के लिए: `/genredeem {plan_key} {days}`",
            ],
        )
        try:
            await context.bot.send_message(chat_id=OWNER_ID, text=admin_alert)
        except Exception as exc:
            record_log(f"Error sending plan request to owner: {exc}", level="WARNING")

        await query.message.reply_text(
            designer_box("SENT TO ADMIN", ["आपकी Plan Request Owner के पास भेज दी गई है। कृपया Custom Redeem Code की प्रतीक्षा करें।"])
        )
        return

    if data == "redeem_prompt":
        context.user_data["awaiting"] = "redeem_code"
        await query.message.reply_text(designer_box("REDEEM CODE", ["कृपया Redeem Code डालें।"]))
        return

    if data.startswith("owner_prefill:"):
        p_key = data.split(":", 1)[1]
        p_title = (await read_state()).get("plans", {}).get(p_key, {}).get("title", p_key.title())
        prefill = (
            f"Namaste {OWNER_USERNAME},\n"
            f"Name: {_display_name(user)}\n"
            f"Username: {_display_username(user)}\n"
            f"Numerical ID: {user.id}\n"
            f"Selected Plan: {p_title}"
        )
        await query.message.reply_text(designer_box("OWNER CONTACT DETAILS", [prefill]))
        return

    if not is_owner(user.id):
        await query.message.reply_text(designer_box("OWNER ONLY", ["यह बटन केवल Owner के लिए है।"]))
        return

    if data == "menu:home":
        await query.message.edit_text(
            designer_box(f"OWNER CONTROL PANEL | {BRAND_NAME}", ["सेक्शन चुनें:"]),
            reply_markup=build_owner_main_menu(),
        )
    elif data.startswith("menu:"):
        sec = data.split(":", 1)[1]
        await query.message.edit_text(
            designer_box(f"OWNER MENU | {sec.upper()}", ["नीचे से विकल्प चुनें:"]),
            reply_markup=build_owner_submenu(sec),
        )
    elif data.startswith("cmd_hint:"):
        cmd_str = data.split(":", 1)[1]
        await query.message.reply_text(designer_box("COMMAND HINT", [f"Command: `{cmd_str}`"]))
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
        await query.message.reply_text(designer_box("CLEANUP & RESTART", ["Temp files clean हो रही हैं और bot restart हो रहा है।"]))
        await trigger_clean_restart(reason="Owner panel cleanup/restart", delay_seconds=1.0)
    elif data.startswith("plan_users:"):
        p_key = data.split(":", 1)[1]
        state = await read_state()
        matches = []
        for uid_s, up in state.get("user_plans", {}).items():
            if up.get("plan_key") == p_key:
                k = state.get("known_users", {}).get(uid_s, {})
                matches.append(
                    f"• User ID: {up.get('generated_id', '-')} | Name: {k.get('name', '-')} | Username: {k.get('username', 'None')} | Num ID: {uid_s}"
                )
        await query.message.reply_text(
            designer_box(f"{p_key.upper()} PLAN USERS", matches if matches else ["इस plan में कोई user नहीं मिला।"])
        )
    elif data == "ban_mgr:prompt_ban":
        context.user_data["awaiting"] = "ban_user_id"
        await query.message.reply_text(designer_box("BAN USER", ["Ban करने के लिए User ID डालें।"]))
    elif data == "ban_mgr:list":
        await cmd_bannedusers(update, context)
    elif data.startswith("do_ban:"):
        target_uid = data.split(":", 1)[1]
        await _execute_ban_user(update, context, target_uid)
    elif data.startswith("do_unban:"):
        target_uid = data.split(":", 1)[1]
        await _execute_unban_user(update, context, target_uid)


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
        page_map = {
            "👑 Owner Panel": 1,
            "➡️ Next Page": min(5, int(context.user_data.get("owner_3x3_page", 1)) + 1),
            "⬅️ Prev Page": max(1, int(context.user_data.get("owner_3x3_page", 1)) - 1),
        }
        if txt in page_map:
            target_page = 1 if txt == "👑 Owner Panel" else page_map[txt]
            context.user_data["owner_3x3_page"] = target_page
            await msg.reply_text(
                designer_box(f"3x3 SHORTCUT GRID | PAGE {target_page}/5", ["नीचे 3x3 shortcut buttons अपडेट हो गए हैं।"]),
                reply_markup=build_owner_3x3_reply_keyboard(target_page),
            )
            return

        shortcut_cmd_map = {
            "➕ Add Admin": cmd_addadmin,
            "➖ Rem Admin": cmd_remadmin,
            "🛡️ Admin Rights": cmd_adminrights,
            "🔐 Permissions": cmd_permissions,
            "📢 Set Force Join": cmd_setforcejoin,
            "📋 List Force Join": cmd_listforcejoin,
            "❌ Rem Force Join": cmd_remforcejoin,
            "💎 Plans (2x2)": cmd_plans,
            "➕ Add Plan": cmd_addplan,
            "✏️ Edit Plan": cmd_editplan,
            "🗑️ Del Plan": cmd_delplan,
            "🎟️ Gen Redeem": cmd_genredeem,
            "🎁 Grant Plan": cmd_grantplan,
            "🚫 Revoke Plan": cmd_revokeplan,
            "🗄️ Set Storage": cmd_setstorage,
            "📦 Get Quiz File": cmd_getfile,
            "📥 Import Quiz": cmd_import,
            "📄 Duplicate Quiz": cmd_duplicate,
            "⏳ Set Expiry": cmd_expiry,
            "📝 Create Quiz": cmd_create,
            "📚 My Quizzes": cmd_myquizzes,
            "⚡ Fast": lambda u, c: cmd_pace(u, c, 7, "Fast"),
            "🐢 Slow": lambda u, c: cmd_pace(u, c, 25, "Slow"),
            "🔵 Normal": lambda u, c: cmd_pace(u, c, 15, "Normal"),
            "⏸️ Pause": cmd_pause,
            "▶️ Resume": cmd_resume,
            "🛑 Stop Quiz": cmd_stop,
            "🌐 HTML Report": cmd_html,
            "📄 PDF Series": cmd_testseries,
            "📣 Broadcast": cmd_broadcast,
            "🛠️ Maintenance": cmd_maintenance,
            "😴 Sleep Mode": cmd_sleep,
            "⏰ Wake Up": cmd_wake,
            "📜 Logs": cmd_logs,
            "📡 Live Log": cmd_livelog,
            "💾 Backup": cmd_backup,
            "🧹 Clean & Restart": lambda u, c: trigger_clean_restart("Owner 3x3 Clean & Restart", 1.0),
        }
        if txt in shortcut_cmd_map:
            await shortcut_cmd_map[txt](update, context)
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
            p_title = (await read_state()).get("plans", {}).get(p_key, {}).get("title", "Ultimate Plan")
            long_msg = designer_box(
                "ULTIMATE PLAN SELECTION",
                [
                    f"{days_num} दिन आपके द्वारा चुना गया।",
                    "",
                    "── Plan Request Summary ──",
                    f"• Name: {_display_name(user)}",
                    f"• Username: {_display_username(user)}",
                    f"• Numerical ID: {user.id}",
                    f"• Plan: {p_title}",
                    f"• Selected Days: {days_num} दिन",
                    "",
                    "नीचे Send to Admin बटन दबाकर यह मैसेज Admin को भेजें:",
                ],
            )
            await msg.reply_text(long_msg, reply_markup=build_send_to_admin_keyboard(p_key, days_num))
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
            parsed = parse_quiz_text(raw_bytes.decode("utf-8", errors="ignore"), default_title=fname)
            if parsed["questions"]:
                draft = context.user_data.get("quiz_draft")
                if draft is not None:
                    draft["questions"].extend(parsed["questions"])
                    await msg.reply_text(
                        designer_box("QUESTIONS ADDED", [f"{len(parsed['questions'])} प्रश्न draft में जुड़े। सेव करने के लिए `/done` भेजें।"])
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
                        designer_box(
                            "QUIZ AUTO-SAVED",
                            [
                                f"• Quiz ID: `{saved['quiz_id']}`",
                                f"• Title: {saved['title']}",
                                f"• Questions: {len(saved['questions'])}",
                            ],
                        )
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
            await msg.reply_text(designer_box("QUIZ UPDATED", [f"Quiz `{editing_qid}` अपडेट हो गई है।"]))
            return

        draft = context.user_data.get("quiz_draft")
        if draft is not None:
            parsed = parse_quiz_text(txt, default_title=draft.get("title", "Quiz"))
            if parsed["questions"]:
                draft["questions"].extend(parsed["questions"])
                await msg.reply_text(
                    designer_box(
                        "DRAFT UPDATED",
                        [
                            f"• Added: {len(parsed['questions'])} questions",
                            f"• Total in Draft: {len(draft['questions'])}",
                            "सेव करने के लिए `/done` भेजें।",
                        ],
                    )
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
                        text=designer_box(
                            "PLAN EXPIRY REMINDER",
                            [
                                f"आपका {item['plan_title']} ({item['remaining_text']} में) समाप्त होने वाला है।",
                                f"• User ID: {item['generated_id']}",
                                f"Renewal या Redeem Code के लिए Owner से संपर्क करें: {OWNER_USERNAME}",
                            ],
                        ),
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
    application.add_handler(CommandHandler(["testseries", "tsr", "mock"], cmd_testseries))
    application.add_handler(CommandHandler("result", cmd_result))

    application.add_handler(CommandHandler("tbsearch", lambda u, c: cmd_simple_reply(u, c, "TEST SEARCH", f"Search ready on {BRAND_NAME}")))
    application.add_handler(CommandHandler("tblogin", lambda u, c: cmd_simple_reply(u, c, "SESSION LOGIN", "Session login updated.")))
    application.add_handler(CommandHandler("tblogout", lambda u, c: cmd_simple_reply(u, c, "SESSION LOGOUT", "Session logged out.")))
    application.add_handler(CommandHandler("lang", lambda u, c: cmd_simple_reply(u, c, "LANGUAGE", f"Language set: {' '.join(c.args) or 'HI/EN'}")))
    application.add_handler(CommandHandler("trans", lambda u, c: cmd_simple_reply(u, c, "TRANSLATE", "Translation ready.")))
    application.add_handler(CommandHandler("summary", lambda u, c: cmd_simple_reply(u, c, "SUMMARY", "Summary ready.")))
    application.add_handler(CommandHandler("solve", lambda u, c: cmd_simple_reply(u, c, "SOLVE", "Solution ready.")))
    application.add_handler(CommandHandler("assignment", lambda u, c: cmd_simple_reply(u, c, "ASSIGNMENT", "Assignment ready.")))
    application.add_handler(CommandHandler("setwatermark", lambda u, c: cmd_simple_reply(u, c, "WATERMARK", f"Active watermark: {BRAND_NAME}")))
    application.add_handler(CommandHandler("setlogo", lambda u, c: cmd_simple_reply(u, c, "LOGO", f"Active brand logo: {BRAND_NAME}")))
    application.add_handler(CommandHandler("batch", cmd_batch))
    application.add_handler(CommandHandler("batches", cmd_batches))
    application.add_handler(CommandHandler("add", lambda u, c: cmd_simple_reply(u, c, "ACCESS ADDED", "Access granted.")))
    application.add_handler(CommandHandler("rem", lambda u, c: cmd_simple_reply(u, c, "ACCESS REMOVED", "Access removed.")))
    application.add_handler(CommandHandler("remall", lambda u, c: cmd_simple_reply(u, c, "ALL ACCESS REMOVED", "All access cleared.")))
    application.add_handler(CommandHandler("setpromo", cmd_setpromo))
    application.add_handler(CommandHandler("ban", cmd_banuser))
    application.add_handler(CommandHandler("addfilter", cmd_addfilter))
    application.add_handler(CommandHandler("removefilter", cmd_removefilter))
    application.add_handler(CommandHandler("listfilters", cmd_listfilters))
    application.add_handler(CommandHandler("clearfilters", cmd_clearfilters))
    application.add_handler(CommandHandler("remove", cmd_add_autodel))
    application.add_handler(CommandHandler("clearlist", cmd_clearlist))
    application.add_handler(CommandHandler("telelogin", lambda u, c: cmd_simple_reply(u, c, "TELEGRAM LOGIN", "Telegram session updated.")))
    application.add_handler(CommandHandler("telelogout", lambda u, c: cmd_simple_reply(u, c, "TELEGRAM LOGOUT", "Telegram session logged out.")))
    application.add_handler(CommandHandler("logout", lambda u, c: cmd_simple_reply(u, c, "LOGOUT", "Logged out.")))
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
