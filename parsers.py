import json
import re
from typing import Any, Dict, List


def parse_quiz_text(raw_text: str, default_title: str = "Untitled Quiz") -> Dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        return {"title": default_title, "questions": []}

    if text.startswith("{") or text.startswith("["):
        try:
            data = json.loads(text)
            q_list = data.get("questions", []) if isinstance(data, dict) else data
            title = data.get("title", default_title) if isinstance(data, dict) else default_title
            cleaned = []
            for item in q_list:
                if isinstance(item, dict) and item.get("question"):
                    opts = item.get("options", [])
                    ans = item.get("answer_index", item.get("answer", 0))
                    if isinstance(ans, str):
                        ans_up = ans.strip().upper()
                        letter_map = {"A": 0, "B": 1, "C": 2, "D": 3}
                        ans = letter_map.get(ans_up, 0)
                    cleaned.append({
                        "question": str(item["question"]).strip(),
                        "options": [str(o).strip() for o in opts[:4]] or ["Option A", "Option B"],
                        "answer_index": max(0, min(int(ans), max(0, len(opts) - 1))),
                        "explanation": str(item.get("explanation", "")).strip(),
                    })
            if cleaned:
                return {"title": str(title).strip() or default_title, "questions": cleaned}
        except Exception:
            pass

    title = default_title
    lines = [ln.rstrip() for ln in text.splitlines()]
    first_non_empty = next((ln.strip() for ln in lines if ln.strip()), "")
    if first_non_empty.lower().startswith("title:"):
        title = first_non_empty.split(":", 1)[1].strip() or default_title

    questions: List[Dict[str, Any]] = []
    cur_q: str = ""
    cur_opts: List[str] = []
    cur_ans: int = 0
    cur_exp: str = ""

    def flush_q() -> None:
        nonlocal cur_q, cur_opts, cur_ans, cur_exp
        if cur_q.strip():
            opts = cur_opts[:4] if cur_opts else ["Option A", "Option B"]
            ans_idx = max(0, min(cur_ans, len(opts) - 1))
            questions.append({
                "question": cur_q.strip(),
                "options": opts,
                "answer_index": ans_idx,
                "explanation": cur_exp.strip(),
            })
        cur_q = ""
        cur_opts = []
        cur_ans = 0
        cur_exp = ""

    opt_regex = re.compile(r"^(?:[A-Da-d][\)\.\:\-]|[1-4][\)\.\:])\s*(.+)$")
    q_regex = re.compile(r"^(?:Q(?:uestion)?\s*\d*[\)\.\:\-]?|\d+[\)\.\:])\s*(.+)$", re.IGNORECASE)

    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln:
            continue
        if ln.lower().startswith("title:"):
            continue
        if ln in ("---", "===", "NEXT", "[NEXT]"):
            flush_q()
            continue

        has_checkmark = ("✅" in ln) or ("✔" in ln) or ("☑" in ln)
        if re.match(r"^(?:ans(?:wer)?|correct|उत्तर)\s*[:\-]", ln, re.IGNORECASE):
            val = re.split(r"[:\-]", ln, maxsplit=1)[1].strip()
            val_clean = val.replace("✅", "").replace("✔", "").strip()
            letter_map = {"A": 0, "B": 1, "C": 2, "D": 3, "1": 0, "2": 1, "3": 2, "4": 3}
            if val_clean.upper() in letter_map:
                cur_ans = letter_map[val_clean.upper()]
            else:
                for idx, opt_text in enumerate(cur_opts):
                    if val_clean.lower() in opt_text.lower() or opt_text.lower() in val_clean.lower():
                        cur_ans = idx
                        break
            continue

        if re.match(r"^(?:ex(?:p|planation)?|व्याख्या|note)\s*[:\-]", ln, re.IGNORECASE):
            cur_exp = re.split(r"[:\-]", ln, maxsplit=1)[1].strip()
            continue

        m_opt = opt_regex.match(ln)
        if m_opt and cur_q:
            opt_val = m_opt.group(1).replace("✅", "").replace("✔", "").replace("☑", "").strip()
            cur_opts.append(opt_val)
            if has_checkmark:
                cur_ans = len(cur_opts) - 1
            continue

        m_q = q_regex.match(ln)
        if m_q and (cur_q and cur_opts):
            flush_q()
            cur_q = m_q.group(1).strip()
            continue

        if not cur_q:
            cur_q = m_q.group(1).strip() if m_q else ln
        else:
            if not cur_opts:
                cur_q = f"{cur_q} {ln}"
            else:
                flush_q()
                cur_q = m_q.group(1).strip() if m_q else ln

    flush_q()
    return {"title": title, "questions": questions}


def parse_polls_to_txt(polls_payload: List[Dict[str, Any]], quiz_title: str = "Poll Export") -> str:
    out_lines = [f"Title: {quiz_title}", ""]
    for idx, p in enumerate(polls_payload, start=1):
        out_lines.append(f"Q{idx}. {p.get('question', '')}")
        options = p.get("options", [])
        correct_idx = p.get("correct_option_id", 0)
        letters = ["A", "B", "C", "D", "E", "F"]
        for o_idx, opt in enumerate(options):
            mark = " ✅" if correct_idx is not None and o_idx == int(correct_idx) else ""
            lbl = letters[o_idx] if o_idx < len(letters) else str(o_idx + 1)
            out_lines.append(f"{lbl}) {opt}{mark}")
        if correct_idx is not None and int(correct_idx) < len(options):
            lbl = letters[int(correct_idx)] if int(correct_idx) < len(letters) else str(int(correct_idx) + 1)
            out_lines.append(f"Answer: {lbl}")
        exp = (p.get("explanation") or "").strip()
        if exp:
            out_lines.append(f"Explanation: {exp}")
        out_lines.append("")
    return "\n".join(out_lines).strip() + "\n"
