import html
import json
import os
import random
from pathlib import Path
from typing import Any, Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from config import BRAND_NAME, OWNER_USERNAME, TEMP_DIR


def _register_unicode_font() -> str:
    """Register a TrueType font capable of rendering Devanagari/Hindi without black box glyphs."""
    candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari[wght].ttf",
        "/usr/share/fonts/truetype/lohit-deva/Lohit-Devanagari.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for fp in candidates:
        if os.path.exists(fp):
            try:
                pdfmetrics.registerFont(TTFont("SanskariUni", fp))
                return "SanskariUni"
            except Exception:
                continue
    return "Helvetica"


def _pdf_safe_text(raw: Any) -> str:
    """Clean text for ReportLab XML/Paragraph without &#x27; or broken entities."""
    s = str(raw or "")
    s = html.unescape(s)
    s = s.replace("&#x27;", "'").replace("&apos;", "'").replace("&quot;", '"')
    return html.escape(s)


def _prepare_questions(questions: List[Dict[str, Any]], shuffle_options: bool = False) -> List[Dict[str, Any]]:
    prepared = []
    for q in questions:
        opts = list(q.get("options", []))
        ans_idx = int(q.get("answer_index", 0))
        correct_text = opts[ans_idx] if 0 <= ans_idx < len(opts) else ""
        if shuffle_options and len(opts) > 1:
            random.shuffle(opts)
            new_ans = opts.index(correct_text) if correct_text in opts else 0
        else:
            new_ans = ans_idx
        prepared.append({
            "question": html.unescape(str(q.get("question", ""))),
            "options": [html.unescape(str(o)) for o in opts],
            "answer_index": new_ans,
            "explanation": html.unescape(str(q.get("explanation", ""))),
        })
    return prepared


def build_html_quiz_file(
    quiz_id: str,
    title: str,
    questions: List[Dict[str, Any]],
    mode: str = "exam",
    section: str = "General",
    watermark: str = BRAND_NAME,
    timer_seconds: int = 20,
) -> Path:
    safe_brand = html.escape(BRAND_NAME)
    safe_title = html.escape(title)
    safe_sec = html.escape(section or "General")
    safe_owner = html.escape(OWNER_USERNAME)
    default_mins = max(1, round((len(questions) * max(10, int(timer_seconds))) / 60) or 33)
    q_json = json.dumps(questions, ensure_ascii=False)

    html_content = f"""<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
<title>{safe_title} | {safe_brand}</title>
<style>
  :root {{
    --bg: #eef2ff;
    --card: #ffffff;
    --soft: #f1f5f9;
    --text: #0f172a;
    --muted: #64748b;
    --purple: #6366f1;
    --purple2: #7c3aed;
    --cyan: #06b6d4;
    --pink: #ec4899;
    --ok: #16a34a;
    --mark: #f59e0b;
    --bad: #dc2626;
    --border: #e2e8f0;
  }}
  body.dark {{
    --bg: #0b1120;
    --card: #111827;
    --soft: #1e293b;
    --text: #f8fafc;
    --muted: #94a3b8;
    --border: #334155;
  }}
  * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
  html, body {{
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    font-family: system-ui, -apple-system, "Noto Sans Devanagari", sans-serif;
    background: var(--bg);
    color: var(--text);
    overflow-x: hidden;
  }}
  .setup-bg {{
    width: 100%;
    min-height: 100dvh;
    background: linear-gradient(155deg, #5b5ce6 0%, #7c3aed 55%, #9333ea 100%);
    padding: 14px;
    display: flex;
    justify-content: center;
    align-items: center;
  }}
  .setup-card {{
    width: 100%;
    max-width: 480px;
    background: var(--card);
    color: var(--text);
    border-radius: 26px;
    padding: 24px 18px 20px;
    box-shadow: 0 22px 50px rgba(15, 23, 42, 0.28);
    text-align: center;
  }}
  .app-icon {{
    width: 72px;
    height: 72px;
    margin: 0 auto 12px;
    border-radius: 20px;
    background: linear-gradient(135deg, #4f46e5, #8b5cf6);
    display: flex;
    align-items: center;
    justify-content: center;
    color: #fff;
    font-size: 32px;
    box-shadow: 0 10px 24px rgba(79, 70, 229, 0.35);
  }}
  .setup-title {{ font-size: 24px; font-weight: 800; margin: 0 0 4px; letter-spacing: -0.3px; }}
  .setup-sub {{ font-size: 13px; color: var(--muted); margin-bottom: 16px; }}
  .mode-tile {{
    display: flex;
    align-items: center;
    gap: 14px;
    text-align: left;
    width: 100%;
    padding: 14px;
    margin-bottom: 10px;
    border-radius: 18px;
    border: 1.5px solid var(--border);
    background: var(--card);
    color: var(--text);
    cursor: pointer;
    transition: all 0.16s ease;
  }}
  .mode-tile.active {{
    border-color: var(--purple2);
    background: rgba(124, 58, 237, 0.06);
    box-shadow: 0 4px 14px rgba(124, 58, 237, 0.12);
  }}
  .mode-badge {{
    width: 50px;
    height: 50px;
    border-radius: 15px;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 22px;
    color: #fff;
    flex-shrink: 0;
  }}
  .mode-badge.exam {{ background: linear-gradient(135deg, #f43f5e, #ec4899); }}
  .mode-badge.prac {{ background: linear-gradient(135deg, #0ea5e9, #06b6d4); }}
  .timer-label {{ text-align: left; font-weight: 700; font-size: 13px; margin: 12px 0 6px; }}
  .timer-input {{
    width: 100%;
    padding: 12px 14px;
    border-radius: 14px;
    border: 1.5px solid var(--border);
    background: var(--card);
    color: var(--text);
    font-size: 15px;
    outline: none;
  }}
  .start-btn {{
    width: 100%;
    margin-top: 14px;
    padding: 14px 18px;
    border: none;
    border-radius: 16px;
    background: linear-gradient(90deg, #6366f1, #8b5cf6);
    color: #fff;
    font-size: 16px;
    font-weight: 700;
    cursor: pointer;
    box-shadow: 0 10px 22px rgba(99, 102, 241, 0.3);
  }}
  .quiz-wrap {{
    display: none;
    width: 100%;
    min-height: 100dvh;
    margin: 0 auto;
    padding-bottom: 84px;
  }}
  .sticky-hdr {{
    position: sticky;
    top: 0;
    z-index: 10;
    background: var(--card);
    border-bottom: 1px solid var(--border);
    padding: 10px 14px;
  }}
  .hdr-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}
  .hdr-left {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .quiz-heading {{ font-size: 16px; font-weight: 800; }}
  .pill-mode {{
    background: #22d3ee;
    color: #083344;
    font-size: 11px;
    font-weight: 800;
    padding: 3px 9px;
    border-radius: 999px;
    text-transform: uppercase;
  }}
  .hdr-right {{ display: flex; align-items: center; gap: 8px; }}
  .circle-btn {{
    width: 34px;
    height: 34px;
    border-radius: 50%;
    border: 1px solid var(--border);
    background: var(--soft);
    color: var(--text);
    font-size: 15px;
    cursor: pointer;
  }}
  .timer-pill {{
    background: #ede9fe;
    color: #5b21b6;
    font-weight: 800;
    font-size: 13px;
    padding: 6px 12px;
    border-radius: 999px;
  }}
  .sub-counts {{
    display: flex;
    justify-content: space-between;
    font-size: 12px;
    color: var(--muted);
    margin-top: 8px;
  }}
  .prog-track {{
    height: 4px;
    background: var(--border);
    border-radius: 999px;
    margin-top: 6px;
    overflow: hidden;
  }}
  .prog-fill {{
    height: 100%;
    width: 1%;
    background: linear-gradient(90deg, #6366f1, #8b5cf6);
    transition: width 0.25s ease;
  }}
  .q-card {{
    margin: 12px;
    background: var(--card);
    border-radius: 22px;
    padding: 18px 16px;
    border: 1px solid var(--border);
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
  }}
  .q-tag {{
    display: inline-block;
    background: #ede9fe;
    color: #5b21b6;
    font-size: 12px;
    font-weight: 700;
    padding: 5px 12px;
    border-radius: 999px;
    margin-bottom: 12px;
  }}
  .q-stem {{
    font-size: 18px;
    font-weight: 700;
    line-height: 1.45;
    margin-bottom: 16px;
  }}
  .choice-btn {{
    width: 100%;
    display: flex;
    align-items: center;
    gap: 12px;
    text-align: left;
    padding: 13px 14px;
    margin-bottom: 10px;
    border-radius: 16px;
    border: 1.5px solid var(--border);
    background: var(--card);
    color: var(--text);
    font-size: 15px;
    cursor: pointer;
  }}
  .choice-circle {{
    width: 28px;
    height: 28px;
    border-radius: 50%;
    background: var(--soft);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 13px;
    font-weight: 700;
    flex-shrink: 0;
  }}
  .choice-btn.is-correct {{
    border-color: var(--ok);
    background: rgba(22, 163, 74, 0.08);
  }}
  .choice-btn.is-correct .choice-circle {{
    background: var(--ok);
    color: #fff;
  }}
  .choice-btn.is-wrong {{
    border-color: var(--bad);
    background: rgba(220, 38, 38, 0.08);
  }}
  .choice-btn.is-wrong .choice-circle {{
    background: var(--bad);
    color: #fff;
  }}
  .choice-btn.is-picked-exam {{
    border-color: var(--purple2);
    background: rgba(124, 58, 237, 0.08);
  }}
  .exp-panel {{
    margin-top: 14px;
    padding: 14px 16px;
    border-radius: 16px;
    background: #fef9c3;
    border-left: 4px solid #eab308;
    color: #1f2937;
    font-size: 14px;
    line-height: 1.5;
  }}
  .fab-nav {{
    position: fixed;
    right: 16px;
    bottom: 76px;
    width: 50px;
    height: 50px;
    border-radius: 50%;
    border: none;
    background: linear-gradient(135deg, #6366f1, #8b5cf6);
    color: #fff;
    font-size: 20px;
    box-shadow: 0 10px 24px rgba(99, 102, 241, 0.35);
    cursor: pointer;
    z-index: 15;
  }}
  .bottom-bar {{
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    background: var(--card);
    border-top: 1px solid var(--border);
    padding: 10px 12px;
    display: flex;
    gap: 8px;
    justify-content: space-between;
    z-index: 12;
  }}
  .nav-action {{
    flex: 1;
    padding: 11px 8px;
    border-radius: 12px;
    border: 1px solid var(--border);
    background: var(--card);
    color: var(--text);
    font-weight: 700;
    font-size: 13px;
    cursor: pointer;
  }}
  .nav-action.primary {{
    background: linear-gradient(90deg, #6366f1, #8b5cf6);
    color: #fff;
    border: none;
  }}
  .sheet-backdrop {{
    display: none;
    position: fixed;
    inset: 0;
    background: rgba(15, 23, 42, 0.45);
    z-index: 30;
    align-items: flex-end;
    justify-content: center;
  }}
  .sheet-card {{
    width: 100%;
    max-width: 540px;
    max-height: 82vh;
    overflow-y: auto;
    background: var(--card);
    border-radius: 24px 24px 0 0;
    padding: 18px 16px 24px;
  }}
  .legend-row {{
    display: flex;
    gap: 14px;
    flex-wrap: wrap;
    font-size: 12px;
    color: var(--muted);
    margin: 10px 0 14px;
  }}
  .dot {{ display: inline-block; width: 12px; height: 12px; border-radius: 4px; margin-right: 4px; vertical-align: middle; }}
  .dot.ans {{ background: var(--purple2); }}
  .dot.mk {{ background: var(--mark); }}
  .dot.un {{ background: var(--border); }}
  .grid-5 {{
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    gap: 8px;
  }}
  .q-num-btn {{
    padding: 11px 0;
    border-radius: 12px;
    border: 1.5px solid var(--border);
    background: var(--card);
    color: var(--text);
    font-weight: 700;
    cursor: pointer;
  }}
  .q-num-btn.answered {{ background: var(--purple2); color: #fff; border-color: var(--purple2); }}
  .q-num-btn.marked {{ background: var(--mark); color: #fff; border-color: var(--mark); }}
  .brand-tag {{ text-align: center; font-size: 12px; color: var(--muted); padding: 10px 14px; }}
</style>
</head>
<body>

<div class="setup-bg" id="setupScreen">
  <div class="setup-card">
    <div class="app-icon">🎓</div>
    <h1 class="setup-title">{safe_title}</h1>
    <div class="setup-sub">◎ Choose your preferred test mode • {safe_brand}</div>

    <button class="mode-tile active" id="tileExam" onclick="pickSetupMode('exam')">
      <div class="mode-badge exam">📝</div>
      <div>
        <div style="font-weight:800;font-size:15px;">Exam Mode</div>
        <div style="font-size:12px;color:var(--muted);">Complete all questions, results shown after submission</div>
      </div>
    </button>

    <button class="mode-tile" id="tilePractice" onclick="pickSetupMode('practice')">
      <div class="mode-badge prac">📖</div>
      <div>
        <div style="font-weight:800;font-size:15px;">Practice Mode</div>
        <div style="font-size:12px;color:var(--muted);">Instant feedback with detailed explanations</div>
      </div>
    </button>

    <div class="timer-label">⏱ Custom Timer (minutes)</div>
    <input class="timer-input" id="customMinutes" type="number" min="1" max="300" placeholder="Default: {default_mins} minutes" />

    <button class="start-btn" onclick="beginTest()">▶ Start Quiz</button>
    <div class="brand-tag" style="margin-top:10px;padding-bottom:2px;">{safe_brand} • {safe_owner} • Section: {safe_sec} • ID: {html.escape(quiz_id)}</div>
  </div>
</div>

<div class="quiz-wrap" id="quizScreen">
  <div class="sticky-hdr">
    <div class="hdr-row">
      <div class="hdr-left">
        <span class="quiz-heading">🗂 {safe_title}</span>
        <span class="pill-mode" id="modeBadge">PRACTICE</span>
      </div>
      <div class="hdr-right">
        <button class="circle-btn" onclick="document.body.classList.toggle('dark')" title="Theme">☾</button>
        <div class="timer-pill" id="liveClock">🕒 33:00</div>
      </div>
    </div>
    <div class="sub-counts">
      <span id="qCounterTop">Question 1 of 100</span>
      <span id="attemptedTop">Attempted: 0/100</span>
    </div>
    <div class="prog-track"><div class="prog-fill" id="progBar"></div></div>
  </div>

  <div class="q-card" id="cardContainer"></div>
  <div class="brand-tag">Created by {safe_brand} ({safe_owner}) • Quiz ID: {html.escape(quiz_id)}</div>

  <button class="fab-nav" onclick="openNav()" title="Question Navigator">⊞</button>

  <div class="bottom-bar">
    <button class="nav-action" onclick="prevQ()">&lt; Previous</button>
    <button class="nav-action" id="markBtn" onclick="toggleMark()">🔖 Mark</button>
    <button class="nav-action primary" id="nextOrSubmitBtn" onclick="nextOrFinish()">Next &gt;</button>
  </div>
</div>

<div class="sheet-backdrop" id="navSheet" onclick="if(event.target===this)closeNav()">
  <div class="sheet-card">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <div style="font-weight:800;font-size:17px;">🗺 Question Navigator</div>
      <button class="circle-btn" onclick="closeNav()">✕</button>
    </div>
    <div class="legend-row">
      <span><i class="dot ans"></i>✓ Answered</span>
      <span><i class="dot mk"></i>🔖 Marked</span>
      <span><i class="dot un"></i>Not Answered</span>
    </div>
    <div class="grid-5" id="navGrid"></div>
  </div>
</div>

<script>
const QS = {q_json};
let mode = {json.dumps(mode)};
let idx = 0;
let answers = {{}};
let marked = {{}};
let totalSec = {default_mins} * 60;
let ticker = null;

function pickSetupMode(m) {{
  mode = m;
  document.getElementById('tileExam').classList.toggle('active', m === 'exam');
  document.getElementById('tilePractice').classList.toggle('active', m === 'practice');
}}

function formatClock(sec) {{
  const s = Math.max(0, sec);
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `🕒 ${{String(m).padStart(2, '0')}}:${{String(r).padStart(2, '0')}}`;
}}

function beginTest() {{
  const inp = parseInt(document.getElementById('customMinutes').value, 10);
  const mins = (!isNaN(inp) && inp > 0) ? inp : {default_mins};
  totalSec = mins * 60;
  document.getElementById('setupScreen').style.display = 'none';
  document.getElementById('quizScreen').style.display = 'block';
  document.getElementById('modeBadge').textContent = mode.toUpperCase();
  document.getElementById('liveClock').textContent = formatClock(totalSec);

  if (ticker) clearInterval(ticker);
  ticker = setInterval(() => {{
    if (totalSec > 0) {{
      totalSec--;
      document.getElementById('liveClock').textContent = formatClock(totalSec);
    }} else {{
      clearInterval(ticker);
      showFinalScore();
    }}
  }}, 1000);

  renderCard();
}}

function renderCard() {{
  const total = QS.length || 1;
  const q = QS[idx] || {{question: "No question", options: [], answer_index: 0, explanation: ""}};
  const attCount = Object.keys(answers).length;
  document.getElementById('qCounterTop').textContent = `Question ${{idx + 1}} of ${{total}}`;
  document.getElementById('attemptedTop').textContent = `Attempted: ${{attCount}}/${{total}}`;
  document.getElementById('progBar').style.width = `${{Math.max(2, ((idx + 1) / total) * 100)}}%`;

  const letters = ['A', 'B', 'C', 'D'];
  const userPick = answers[idx];
  let optsHtml = '';

  (q.options || []).forEach((op, i) => {{
    let cls = 'choice-btn';
    if (mode === 'practice' && userPick !== undefined) {{
      if (i === q.answer_index) cls += ' is-correct';
      else if (i === userPick) cls += ' is-wrong';
    }} else if (userPick === i) {{
      cls += ' is-picked-exam';
    }}
    const lbl = letters[i] || String(i + 1);
    optsHtml += `
      <button class="${{cls}}" onclick="chooseChoice(${{i}})">
        <span class="choice-circle">${{lbl}}</span>
        <span>${{op}}</span>
      </button>
    `;
  }});

  let expHtml = '';
  if (mode === 'practice' && userPick !== undefined && q.explanation) {{
    expHtml = `<div class="exp-panel"><div style="font-weight:800;margin-bottom:4px;">💡 Explanation</div>${{q.explanation}}</div>`;
  }}

  document.getElementById('cardContainer').innerHTML = `
    <div class="q-tag">? Question ${{idx + 1}} of ${{total}}</div>
    <div class="q-stem">${{q.question}}</div>
    ${{optsHtml}}
    ${{expHtml}}
  `;

  document.getElementById('markBtn').textContent = marked[idx] ? "★ Marked" : "🔖 Mark";
  const nextBtn = document.getElementById('nextOrSubmitBtn');
  nextBtn.textContent = (idx === total - 1) ? "Submit ✓" : "Next >";
}}

function chooseChoice(i) {{
  answers[idx] = i;
  renderCard();
}}

function toggleMark() {{
  marked[idx] = !marked[idx];
  renderCard();
}}

function prevQ() {{
  if (idx > 0) {{ idx--; renderCard(); }}
}}

function nextOrFinish() {{
  if (idx < QS.length - 1) {{
    idx++;
    renderCard();
  }} else {{
    showFinalScore();
  }}
}}

function openNav() {{
  const grid = document.getElementById('navGrid');
  grid.innerHTML = '';
  QS.forEach((_, i) => {{
    const b = document.createElement('button');
    let cls = 'q-num-btn';
    if (marked[i]) cls += ' marked';
    else if (answers[i] !== undefined) cls += ' answered';
    b.className = cls;
    b.textContent = String(i + 1);
    b.onclick = () => {{ idx = i; closeNav(); renderCard(); }};
    grid.appendChild(b);
  }});
  document.getElementById('navSheet').style.display = 'flex';
}}

function closeNav() {{
  document.getElementById('navSheet').style.display = 'none';
}}

function showFinalScore() {{
  if (ticker) clearInterval(ticker);
  let okC = 0, badC = 0, skipC = 0;
  QS.forEach((q, i) => {{
    if (answers[i] === undefined) skipC++;
    else if (answers[i] === q.answer_index) okC++;
    else badC++;
  }});
  const pct = QS.length ? ((okC / QS.length) * 100).toFixed(1) : '0.0';
  document.getElementById('cardContainer').innerHTML = `
    <div class="q-tag">🏆 Quiz Completed!</div>
    <h2 style="margin:6px 0 12px;">{safe_brand} Score Report</h2>
    <p><strong>Correct:</strong> ${{okC}} | <strong>Wrong:</strong> ${{badC}} | <strong>Skipped:</strong> ${{skipC}}</p>
    <p><strong>Accuracy / Score:</strong> ${{pct}}%</p>
    <button class="start-btn" onclick="location.reload()">Restart Test</button>
  `;
}}
</script>
</body>
</html>
"""
    out_path = TEMP_DIR / f"{quiz_id}_test.html"
    out_path.write_text(html_content, encoding="utf-8")
    return out_path


def build_pdf_test_series(
    file_stem: str,
    title: str,
    questions: List[Dict[str, Any]],
    mode: str = "normal",
    solution_display: str = "end",
    highlight_hex: str = "#16a34a",
    watermark: str = BRAND_NAME,
    section: str = "Test Series",
    shuffle_options: bool = False,
    institute: str = BRAND_NAME,
    tagline: str = "",
    address: str = "",
    time_label: str = "",
    marks_label: str = "",
    test_number: str = "",
    series_code: str = "",
    marks_per_q: str = "1",
    negative_mark: str = "0",
    watermark_opacity: float = 0.08,
    font_size_en: int = 10,
    font_size_hi: int = 10,
    bold_regional: bool = False,
    omr: bool = False,
    logo_path: Optional[str] = None,
) -> Path:
    prepared = _prepare_questions(questions, shuffle_options=shuffle_options)
    out_path = TEMP_DIR / f"{file_stem}.pdf"
    font_name = _register_unicode_font()

    styles = getSampleStyleSheet()
    inst_name = _pdf_safe_text(institute or BRAND_NAME)
    title_style = ParagraphStyle(
        "BrandTitle",
        parent=styles["Heading1"],
        fontName=font_name,
        fontSize=15,
        leading=19,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=3,
    )
    sub_style = ParagraphStyle(
        "BrandSub",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#475569"),
        spaceAfter=8,
    )
    q_style = ParagraphStyle(
        "QStyle",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=max(8, int(font_size_hi or font_size_en or 10)),
        leading=14.5,
        textColor=colors.HexColor("#111827"),
        spaceBefore=5,
        spaceAfter=2,
    )
    opt_style = ParagraphStyle(
        "OptStyle",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=max(8, int(font_size_en or 9.5)),
        leading=13,
        leftIndent=12,
        textColor=colors.HexColor("#1f2937"),
    )
    key_cell_style = ParagraphStyle(
        "KeyCell",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=8.5,
        leading=11.5,
        textColor=colors.HexColor("#111827"),
    )

    meta_parts = [
        f"Brand: {BRAND_NAME}",
        f"Institute: {inst_name}",
        f"Section: {_pdf_safe_text(section)}",
        f"Mode: {_pdf_safe_text(mode)}",
        f"Owner: {_pdf_safe_text(OWNER_USERNAME)}",
    ]
    if tagline:
        meta_parts.append(f"Tagline: {_pdf_safe_text(tagline)}")
    if address:
        meta_parts.append(f"Address: {_pdf_safe_text(address)}")
    if time_label:
        meta_parts.append(f"Time: {_pdf_safe_text(time_label)}")
    if marks_label:
        meta_parts.append(f"Marks: {_pdf_safe_text(marks_label)}")
    if test_number:
        meta_parts.append(f"Test No: {_pdf_safe_text(test_number)}")
    if series_code:
        meta_parts.append(f"Series: {_pdf_safe_text(series_code)}")
    meta_parts.append(f"+{_pdf_safe_text(marks_per_q)} / -{_pdf_safe_text(negative_mark)}")

    story = [
        Paragraph(f"{_pdf_safe_text(BRAND_NAME)} | {_pdf_safe_text(title)}", title_style),
        Paragraph(" | ".join(meta_parts), sub_style),
    ]

    letters = ["A", "B", "C", "D", "E"]
    key_rows = [[
        Paragraph("Q.No", key_cell_style),
        Paragraph("Answer", key_cell_style),
        Paragraph("Explanation", key_cell_style),
    ]]

    for idx, q in enumerate(prepared, start=1):
        q_txt = _pdf_safe_text(q.get("question", ""))
        ans_idx = int(q.get("answer_index", 0))
        opts = q.get("options", [])
        ans_letter = letters[ans_idx] if 0 <= ans_idx < len(letters) else "A"
        exp_txt = _pdf_safe_text(q.get("explanation", "") or "-")

        if mode != "keyonly":
            q_line = f"Q{idx}. {q_txt}"
            if bold_regional:
                q_line = f"<b>{q_line}</b>"
            story.append(Paragraph(q_line, q_style))

            for o_idx, opt in enumerate(opts):
                lbl = letters[o_idx] if o_idx < len(letters) else str(o_idx + 1)
                opt_esc = _pdf_safe_text(opt)
                if mode == "highlight" and o_idx == ans_idx:
                    story.append(
                        Paragraph(
                            f"<font color='{_pdf_safe_text(highlight_hex)}'>{lbl}) {opt_esc} [Correct]</font>",
                            opt_style,
                        )
                    )
                else:
                    story.append(Paragraph(f"{lbl}) {opt_esc}", opt_style))

            if mode == "inline" or solution_display in ("inline", "both"):
                story.append(
                    Paragraph(
                        f"Ans: {ans_letter} | Exp: {exp_txt}",
                        opt_style,
                    )
                )
            story.append(Spacer(1, 2.5 * mm))

        key_rows.append([
            Paragraph(f"Q{idx}", key_cell_style),
            Paragraph(ans_letter, key_cell_style),
            Paragraph(exp_txt, key_cell_style),
        ])

    if solution_display != "none" and (mode in ("keyonly", "normal") or solution_display in ("end", "both", "keyonly")):
        story.append(Spacer(1, 4 * mm))
        story.append(Paragraph(f"Answer Key & Solutions | {_pdf_safe_text(BRAND_NAME)}", title_style))
        tbl = Table(key_rows, colWidths=[18 * mm, 20 * mm, 133 * mm])
        tbl.setStyle(
            TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ])
        )
        story.append(tbl)

    if omr and prepared:
        story.append(Spacer(1, 6 * mm))
        story.append(Paragraph(f"OMR Sheet | {_pdf_safe_text(BRAND_NAME)}", title_style))
        omr_rows = [[
            Paragraph("Q.No", key_cell_style),
            Paragraph("(A)", key_cell_style),
            Paragraph("(B)", key_cell_style),
            Paragraph("(C)", key_cell_style),
            Paragraph("(D)", key_cell_style),
        ]]
        for idx in range(1, len(prepared) + 1):
            omr_rows.append([
                Paragraph(str(idx), key_cell_style),
                Paragraph("O", key_cell_style),
                Paragraph("O", key_cell_style),
                Paragraph("O", key_cell_style),
                Paragraph("O", key_cell_style),
            ])
        omr_tbl = Table(omr_rows, colWidths=[24 * mm, 36 * mm, 36 * mm, 36 * mm, 36 * mm])
        omr_tbl.setStyle(
            TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ])
        )
        story.append(omr_tbl)

    op_val = max(0.02, min(0.6, float(watermark_opacity or 0.08)))
    wm_str = str(watermark or BRAND_NAME)

    def draw_header_footer(canvas_obj, doc_obj):
        canvas_obj.saveState()
        canvas_obj.setFont(font_name, 30)
        canvas_obj.setFillColor(colors.Color(0.4, 0.4, 0.4, alpha=op_val))
        canvas_obj.saveState()
        canvas_obj.translate(105 * mm, 148 * mm)
        canvas_obj.rotate(35)
        canvas_obj.drawCentredString(0, 0, wm_str)
        canvas_obj.restoreState()

        if logo_path and os.path.exists(logo_path):
            try:
                canvas_obj.drawImage(logo_path, 172 * mm, 274 * mm, width=22 * mm, height=22 * mm, mask="auto")
            except Exception:
                pass

        canvas_obj.setFont(font_name, 8)
        canvas_obj.setFillColor(colors.HexColor("#64748b"))
        canvas_obj.drawString(15 * mm, 10 * mm, f"{BRAND_NAME} ({OWNER_USERNAME})")
        canvas_obj.drawRightString(195 * mm, 10 * mm, f"Page {doc_obj.page}")
        canvas_obj.restoreState()

    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=18 * mm,
    )
    doc.build(story, onFirstPage=draw_header_footer, onLaterPages=draw_header_footer)
    return out_path
