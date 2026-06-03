"""
专注计时器 — 记录学习专注时间，可视化时间分布，提供完整历史记录。

功能:
  - 正计时：开始 / 暂停 / 结束
  - 今日专注分布图（饼图 + 时间线）
  - 每日统计：总时长、会话次数、平均时长
  - 历史记录：按日期浏览所有会话
  - 数据持久化到 SQLite

用法:
  python focus_timer.py
"""

import tkinter as tk
from tkinter import ttk, messagebox
import sqlite3
import os
import threading
import time as time_mod
from datetime import datetime, date, timedelta
from pathlib import Path

# ============================================================
# 数据库
# ============================================================
DB_DIR = Path(os.environ.get("LOCALAPPDATA", os.path.expanduser("~/.local/share"))) / "FocusTimer"
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / "focus.db"


def db_connect():
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def db_init():
    conn = db_connect()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            date        TEXT NOT NULL,
            start_time  TEXT NOT NULL,
            end_time    TEXT,
            duration    INTEGER DEFAULT 0,
            status      TEXT DEFAULT 'completed'   -- 'completed' | 'abandoned'
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_date ON sessions(date);
    """)
    conn.commit()
    conn.close()


def db_add_session(date_str: str, start_str: str) -> int:
    conn = db_connect()
    cur = conn.execute("INSERT INTO sessions (date, start_time) VALUES (?, ?)",
                       (date_str, start_str))
    conn.commit()
    sid = cur.lastrowid
    conn.close()
    return sid


def db_end_session(session_id: int, end_str: str, duration: int, status: str = 'completed'):
    conn = db_connect()
    conn.execute("UPDATE sessions SET end_time=?, duration=?, status=? WHERE id=?",
                 (end_str, duration, status, session_id))
    conn.commit()
    conn.close()


def db_get_today_sessions() -> list[dict]:
    today = date.today().isoformat()
    conn = db_connect()
    rows = conn.execute(
        "SELECT id, start_time, end_time, duration, status FROM sessions WHERE date=? ORDER BY start_time DESC",
        (today,)
    ).fetchall()
    conn.close()
    return [{"id": r[0], "start_time": r[1], "end_time": r[2], "duration": r[3], "status": r[4]} for r in rows]


def db_get_date_summary(target_date: str) -> dict:
    conn = db_connect()
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(duration), 0), COALESCE(AVG(duration), 0), COALESCE(MAX(duration), 0) FROM sessions WHERE date=? AND status='completed'",
        (target_date,)
    ).fetchone()
    conn.close()
    return {"count": row[0], "total": row[1], "avg": int(row[2]), "max": row[3]}


def db_get_history_dates(limit: int = 30) -> list[dict]:
    conn = db_connect()
    rows = conn.execute(
        """SELECT date, COUNT(*) as cnt, COALESCE(SUM(duration), 0) as total
           FROM sessions WHERE status='completed'
           GROUP BY date ORDER BY date DESC LIMIT ?""",
        (limit,)
    ).fetchall()
    conn.close()
    return [{"date": r[0], "count": r[1], "total": r[2]} for r in rows]


def db_get_sessions_for_date(target_date: str) -> list[dict]:
    conn = db_connect()
    rows = conn.execute(
        "SELECT id, start_time, end_time, duration, status FROM sessions WHERE date=? ORDER BY start_time",
        (target_date,)
    ).fetchall()
    conn.close()
    return [{"id": r[0], "start_time": r[1], "end_time": r[2], "duration": r[3], "status": r[4]} for r in rows]


# ============================================================
# 配色
# ============================================================
C = {
    "bg":       "#0d1117",
    "card":     "#161b22",
    "card2":    "#21262d",
    "border":   "#30363d",
    "text":     "#e6edf3",
    "subtext":  "#8b949e",
    "accent":   "#58a6ff",
    "green":    "#3fb950",
    "orange":   "#d2991d",
    "red":      "#f85149",
    "purple":   "#a371f7",
    "pink":     "#db61a2",
    "cyan":     "#39c5cf",
}

FONT_BIG    = ("Segoe UI", 64, "bold")
FONT_TITLE  = ("Segoe UI", 16, "bold")
FONT_BODY   = ("Segoe UI", 12)
FONT_SMALL  = ("Segoe UI", 10)
FONT_MONO   = ("Consolas", 11)


def fmt_duration(seconds: int) -> str:
    if seconds < 0:
        seconds = 0
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def fmt_duration_long(seconds: int) -> str:
    if seconds < 0:
        seconds = 0
    h = seconds // 3600
    m = (seconds % 3600) // 60
    if h > 0:
        return f"{h}小时{m}分钟"
    if m > 0:
        return f"{m}分钟"
    return f"{seconds}秒"


def fmt_time(iso_str: str) -> str:
    if not iso_str:
        return "--:--"
    try:
        return datetime.fromisoformat(iso_str).strftime("%H:%M")
    except Exception:
        return iso_str


# ============================================================
# 自定义组件
# ============================================================

class CircleProgress(tk.Canvas):
    """环形进度条 — 显示今日目标完成度。"""

    def __init__(self, parent, size=160, **kw):
        super().__init__(parent, width=size, height=size,
                         bg=C["card"], highlightthickness=0, **kw)
        self._size = size
        self._pct = 0
        self._text = "0%"
        self._sub = ""

    def set_progress(self, pct: float, text: str, sub: str):
        self._pct = min(pct, 1.0)
        self._text = text
        self._sub = sub
        self._draw()

    def _draw(self):
        self.delete("all")
        s = self._size
        cx, cy = s // 2, s // 2
        r = s // 2 - 16
        w = 12

        # 背景环
        self.create_arc(cx - r, cy - r, cx + r, cy + r,
                        start=90, extent=360, width=w,
                        outline=C["card2"], style="arc")

        # 进度弧（从 12 点顺时针）
        if self._pct > 0:
            extent = -self._pct * 360
            self.create_arc(cx - r, cy - r, cx + r, cy + r,
                            start=90, extent=extent, width=w,
                            outline=C["accent"], style="arc")

        # 文字
        self.create_text(cx, cy - 8, text=self._text, font=FONT_TITLE,
                         fill=C["text"])
        if self._sub:
            self.create_text(cx, cy + 22, text=self._sub, font=FONT_SMALL,
                             fill=C["subtext"])


class SessionTimeline(tk.Canvas):
    """今日会话时间线 — 横向甘特图风格。"""

    def __init__(self, parent, **kw):
        super().__init__(parent, bg=C["card"], highlightthickness=0, **kw)
        self._sessions: list[dict] = []

    def set_sessions(self, sessions: list[dict]):
        self._sessions = sessions
        self._draw()

    def _draw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 50 or h < 50:
            return

        sessions = [s for s in self._sessions if s["duration"] > 0 and s["end_time"]]
        if not sessions:
            self.create_text(w // 2, h // 2, text="暂无专注记录\n点击「开始」开启第一个专注会话",
                             font=FONT_BODY, fill=C["subtext"], justify="center")
            return

        # 计算今日时间跨度
        today = date.today()
        day_start = datetime(today.year, today.month, today.day, 0, 0)
        day_end = datetime(today.year, today.month, today.day, 23, 59, 59)
        total_seconds = 24 * 3600

        row_h = 32
        margin_l, margin_r, margin_t, margin_b = 55, 20, 15, 10

        # 只画前 N 条
        max_items = (h - margin_t - margin_b) // row_h
        visible = sessions[:max_items]
        visible.reverse()  # 早的在上

        for i, s in enumerate(visible):
            y = margin_t + i * row_h
            try:
                st = datetime.fromisoformat(s["start_time"])
                et = datetime.fromisoformat(s["end_time"])
            except Exception:
                continue

            start_offset = (st - day_start).total_seconds() / total_seconds
            end_offset = (et - day_start).total_seconds() / total_seconds
            x1 = margin_l + start_offset * (w - margin_l - margin_r)
            x2 = margin_l + end_offset * (w - margin_l - margin_r)
            if x2 - x1 < 6:
                x2 = x1 + 6

            color = C["green"]
            # 时间标签
            self.create_text(margin_l - 8, y + row_h // 2, anchor="e",
                             text=f"{st.strftime('%H:%M')}-{et.strftime('%H:%M')}",
                             font=FONT_SMALL, fill=C["subtext"])

            # 条形图
            self.create_rectangle(x1, y + 4, x2, y + row_h - 4,
                                  fill=color, outline="", tags=f"bar_{i}")

            # 时长标签
            self.create_text(x2 + 5, y + row_h // 2, anchor="w",
                             text=fmt_duration(s["duration"]),
                             font=FONT_SMALL, fill=C["text"])

        # 标签
        if len(sessions) > max_items:
            self.create_text(w // 2, h - 8, text=f"... 还有 {len(sessions) - max_items} 条记录",
                             font=FONT_SMALL, fill=C["subtext"])


class StatCard(tk.Frame):
    """统计卡片。"""

    def __init__(self, parent, label: str, color: str, **kw):
        super().__init__(parent, bg=C["card2"], padx=14, pady=10, **kw)
        self._value_label = tk.Label(self, text="--", font=("Segoe UI", 22, "bold"),
                                     bg=C["card2"], fg=color)
        self._value_label.pack()
        tk.Label(self, text=label, font=FONT_SMALL, bg=C["card2"], fg=C["subtext"]).pack()

    def set_value(self, value: str):
        self._value_label.config(text=value)


# ============================================================
# 主应用
# ============================================================

class FocusTimer:
    def __init__(self):
        db_init()
        self._root = tk.Tk()
        self._root.title("专注计时器")
        self._root.geometry("960x740")
        self._root.configure(bg=C["bg"])
        self._root.minsize(800, 640)

        # 状态
        self._running = False          # 是否正在计时
        self._elapsed = 0              # 当前会话已过秒数
        self._session_id: int | None = None
        self._session_start: str | None = None
        self._timer_job: str | None = None
        self._paused_accumulated = 0   # 暂停期间累计的专注秒数（本次会话中）
        self._view_date = date.today()

        self._build_ui()
        self._load_today()

        self._root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ================================================================
    # UI 构建
    # ================================================================

    def _build_ui(self):
        # === 顶部栏 ===
        topbar = tk.Frame(self._root, bg=C["card"], height=48)
        topbar.pack(fill="x")
        tk.Label(topbar, text="🔥 专注计时器", font=FONT_TITLE,
                 bg=C["card"], fg=C["text"]).pack(side="left", padx=20, pady=10)
        self._status_dot = tk.Label(topbar, text="⚪ 就绪", font=FONT_SMALL,
                                    bg=C["card"], fg=C["subtext"])
        self._status_dot.pack(side="right", padx=20, pady=10)

        # === 主体 ===
        body = tk.Frame(self._root, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=16, pady=12)

        # 左侧 — 计时器 + 统计
        left = tk.Frame(body, bg=C["bg"], width=420)
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))
        left.pack_propagate(False)

        # 计时器卡片
        timer_card = tk.Frame(left, bg=C["card"])
        timer_card.pack(fill="x", pady=(0, 8))

        self._timer_label = tk.Label(timer_card, text="00:00", font=FONT_BIG,
                                     bg=C["card"], fg=C["text"])
        self._timer_label.pack(pady=(24, 4))

        self._session_status_label = tk.Label(timer_card, text="准备开始专注",
                                              font=FONT_BODY, bg=C["card"], fg=C["subtext"])
        self._session_status_label.pack(pady=(0, 16))

        # 按钮行
        btn_row = tk.Frame(timer_card, bg=C["card"])
        btn_row.pack(pady=(0, 20))

        self._btn_start = tk.Button(btn_row, text="▶  开始", font=FONT_BODY,
                                    bg=C["green"], fg="#000", relief="flat",
                                    padx=28, pady=8, cursor="hand2",
                                    command=self._on_start)
        self._btn_start.pack(side="left", padx=6)

        self._btn_pause = tk.Button(btn_row, text="⏸  暂停", font=FONT_BODY,
                                    bg=C["orange"], fg="#000", relief="flat",
                                    padx=28, pady=8, cursor="hand2",
                                    command=self._on_pause, state="disabled")
        self._btn_pause.pack(side="left", padx=6)

        self._btn_stop = tk.Button(btn_row, text="■  结束", font=FONT_BODY,
                                   bg=C["card2"], fg=C["red"], relief="flat",
                                   padx=28, pady=8, cursor="hand2",
                                   command=self._on_stop, state="disabled")
        self._btn_stop.pack(side="left", padx=6)

        # 目标进度环
        self._circle = CircleProgress(timer_card, size=140)
        self._circle.pack(pady=(0, 16))

        # 统计卡片行
        stats_row = tk.Frame(left, bg=C["bg"])
        stats_row.pack(fill="x")

        self._stat_total = StatCard(stats_row, "今日总专注", C["accent"])
        self._stat_total.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self._stat_count = StatCard(stats_row, "专注次数", C["green"])
        self._stat_count.pack(side="left", fill="x", expand=True, padx=4)
        self._stat_avg = StatCard(stats_row, "平均时长", C["purple"])
        self._stat_avg.pack(side="left", fill="x", expand=True, padx=4)
        self._stat_max = StatCard(stats_row, "最长专注", C["orange"])
        self._stat_max.pack(side="left", fill="x", expand=True, padx=(4, 0))

        # === 右侧 — 时间线 + 历史 ===
        right = tk.Frame(body, bg=C["bg"], width=480)
        right.pack(side="right", fill="both", expand=True)
        right.pack_propagate(False)

        # 今日时间线卡片
        timeline_card = tk.Frame(right, bg=C["card"])
        timeline_card.pack(fill="both", expand=True, pady=(0, 8))

        tl_header = tk.Frame(timeline_card, bg=C["card"])
        tl_header.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(tl_header, text="📋 今日时间线", font=FONT_TITLE,
                 bg=C["card"], fg=C["text"]).pack(side="left")
        self._today_date_label = tk.Label(tl_header, text="", font=FONT_SMALL,
                                          bg=C["card"], fg=C["subtext"])
        self._today_date_label.pack(side="right")

        self._timeline = SessionTimeline(timeline_card)
        self._timeline.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        # 历史记录卡片
        history_card = tk.Frame(right, bg=C["card"])
        history_card.pack(fill="both", expand=False)

        hist_header = tk.Frame(history_card, bg=C["card"])
        hist_header.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(hist_header, text="📅 历史记录", font=FONT_TITLE,
                 bg=C["card"], fg=C["text"]).pack(side="left")

        # 历史列表（带滚动条）
        hist_list_frame = tk.Frame(history_card, bg=C["card"])
        hist_list_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        self._history_tree = ttk.Treeview(hist_list_frame,
                                          columns=("date", "count", "total"),
                                          show="headings", height=8)
        self._history_tree.heading("date", text="日期")
        self._history_tree.heading("count", text="次数")
        self._history_tree.heading("total", text="总时长")
        self._history_tree.column("date", width=120, anchor="center")
        self._history_tree.column("count", width=80, anchor="center")
        self._history_tree.column("total", width=120, anchor="center")

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview",
                        background=C["card2"],
                        foreground=C["text"],
                        fieldbackground=C["card2"],
                        rowheight=30,
                        font=FONT_SMALL)
        style.configure("Treeview.Heading",
                        background=C["border"],
                        foreground=C["text"],
                        font=FONT_SMALL)
        style.map("Treeview", background=[("selected", C["accent"])])

        self._history_tree.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(hist_list_frame, orient="vertical",
                                  command=self._history_tree.yview)
        scrollbar.pack(side="right", fill="y")
        self._history_tree.configure(yscrollcommand=scrollbar.set)

        # 双击历史日期查看详情
        self._history_tree.bind("<Double-1>", self._on_history_double_click)

    # ================================================================
    # 计时引擎
    # ================================================================

    def _on_start(self):
        if self._running:
            return

        self._running = True
        now = datetime.now()
        self._session_start = now.isoformat()
        self._session_id = db_add_session(now.strftime("%Y-%m-%d"), self._session_start)
        self._elapsed = 0
        self._paused_accumulated = 0

        self._btn_start.config(state="disabled")
        self._btn_pause.config(state="normal", text="⏸  暂停", bg=C["orange"])
        self._btn_stop.config(state="normal")

        self._status_dot.config(text="🟢 专注中", fg=C["green"])
        self._session_status_label.config(text="专注中...", fg=C["green"])

        self._tick()

    def _on_pause(self):
        if not self._running:
            # 恢复
            self._on_start()
            return

        # 暂停计时
        self._running = False
        if self._timer_job:
            self._root.after_cancel(self._timer_job)
            self._timer_job = None

        self._paused_accumulated = self._elapsed

        self._btn_pause.config(text="▶  继续", bg=C["green"])
        self._status_dot.config(text="🟡 暂停中", fg=C["orange"])
        self._session_status_label.config(text="已暂停", fg=C["orange"])

    def _on_stop(self):
        if not self._running and self._paused_accumulated == 0 and self._session_id is None:
            return

        if self._running:
            self._running = False
            if self._timer_job:
                self._root.after_cancel(self._timer_job)
                self._timer_job = None

        # 保存会话
        if self._session_id is not None:
            now = datetime.now()
            duration = self._paused_accumulated if self._paused_accumulated > 0 else self._elapsed
            if duration < 10:
                # 太短标记为放弃
                db_end_session(self._session_id, now.isoformat(), duration, "abandoned")
            else:
                db_end_session(self._session_id, now.isoformat(), duration, "completed")

        self._reset_ui()
        self._load_today()

    def _reset_ui(self):
        self._running = False
        self._elapsed = 0
        self._paused_accumulated = 0
        self._session_id = None
        self._session_start = None
        if self._timer_job:
            self._root.after_cancel(self._timer_job)
            self._timer_job = None

        self._timer_label.config(text="00:00", fg=C["text"])
        self._btn_start.config(state="normal")
        self._btn_pause.config(state="disabled", text="⏸  暂停")
        self._btn_stop.config(state="disabled")
        self._status_dot.config(text="⚪ 就绪", fg=C["subtext"])
        self._session_status_label.config(text="准备开始专注", fg=C["subtext"])

    def _tick(self):
        if not self._running:
            return

        self._elapsed += 1
        self._timer_label.config(text=fmt_duration(self._elapsed))

        # 更新进度环
        today_total = (db_get_date_summary(date.today().isoformat())["total"] + self._elapsed)
        goal = 4 * 3600  # 默认目标 4 小时
        pct = today_total / goal
        self._circle.set_progress(pct, fmt_duration(today_total), f"目标 {fmt_duration(goal)}")

        # 实时更新统计
        self._update_stats()

        self._timer_job = self._root.after(1000, self._tick)

    # ================================================================
    # 数据加载
    # ================================================================

    def _load_today(self):
        sessions = db_get_today_sessions()
        self._timeline.set_sessions(sessions)
        self._today_date_label.config(text=date.today().isoformat())
        self._update_stats()
        self._load_history()

    def _update_stats(self):
        today = date.today().isoformat()
        summary = db_get_date_summary(today)

        # 加上当前正在计时的
        if self._running:
            summary["total"] += self._elapsed
            summary["count"] += 1
            if self._elapsed > summary["max"]:
                summary["max"] = self._elapsed

        self._stat_total.set_value(fmt_duration_long(summary["total"]))
        self._stat_count.set_value(f"{summary['count']} 次")
        self._stat_avg.set_value(fmt_duration_long(summary["avg"]) if summary["count"] > 0 else "--")
        self._stat_max.set_value(fmt_duration_long(summary["max"]) if summary["max"] > 0 else "--")

        # 更新进度环（未计时时）
        if not self._running:
            goal = 4 * 3600
            pct = summary["total"] / goal
            self._circle.set_progress(pct, fmt_duration(summary["total"]), f"目标 {fmt_duration(goal)}")

    def _load_history(self):
        self._history_tree.delete(*self._history_tree.get_children())
        rows = db_get_history_dates(30)
        for r in rows:
            # 高亮今天
            tags = ("today",) if r["date"] == date.today().isoformat() else ()
            self._history_tree.insert("", "end",
                                      values=(r["date"], f"{r['count']}次", fmt_duration(r["total"])),
                                      tags=tags)
        self._history_tree.tag_configure("today", background=C["card2"], foreground=C["accent"])

    def _on_history_double_click(self, event):
        sel = self._history_tree.selection()
        if not sel:
            return
        values = self._history_tree.item(sel[0], "values")
        target_date = values[0]
        self._show_date_detail(target_date)

    def _show_date_detail(self, target_date: str):
        sessions = db_get_sessions_for_date(target_date)
        summary = db_get_date_summary(target_date)

        detail = tk.Toplevel(self._root)
        detail.title(f"专注记录 — {target_date}")
        detail.geometry("600x450")
        detail.configure(bg=C["bg"])
        detail.transient(self._root)

        # 标题
        header = tk.Frame(detail, bg=C["card"])
        header.pack(fill="x")
        tk.Label(header, text=f"📋 {target_date} 专注记录", font=FONT_TITLE,
                 bg=C["card"], fg=C["text"]).pack(padx=16, pady=12)

        # 统计摘要
        summary_frame = tk.Frame(detail, bg=C["bg"])
        summary_frame.pack(fill="x", padx=16, pady=(12, 0))

        StatCard(summary_frame, "总时长", C["accent"]).pack(side="left", fill="x", expand=True, padx=4)
        StatCard(summary_frame, "次数", C["green"]).pack(side="left", fill="x", expand=True, padx=4)

        # 会话列表
        list_frame = tk.Frame(detail, bg=C["card"])
        list_frame.pack(fill="both", expand=True, padx=16, pady=12)

        tree = ttk.Treeview(list_frame, columns=("time", "duration", "status"),
                            show="headings")
        tree.heading("time", text="时间")
        tree.heading("duration", text="时长")
        tree.heading("status", text="状态")
        tree.column("time", width=250, anchor="center")
        tree.column("duration", width=120, anchor="center")
        tree.column("status", width=80, anchor="center")

        for s in sessions:
            time_range = f"{fmt_time(s['start_time'])} → {fmt_time(s['end_time'])}"
            status = "✅" if s["status"] == "completed" else "❌"
            dur = fmt_duration(s["duration"])
            tree.insert("", "end", values=(time_range, dur, status))

        tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(list_frame, orient="vertical", command=tree.yview)
        sb.pack(side="right", fill="y")
        tree.configure(yscrollcommand=sb.set)

        # 关闭按钮
        tk.Button(detail, text="关闭", font=FONT_BODY, bg=C["card2"], fg=C["text"],
                  relief="flat", padx=24, pady=6, cursor="hand2",
                  command=detail.destroy).pack(pady=(0, 14))

        # 更新统计数值
        for child in summary_frame.winfo_children():
            if isinstance(child, StatCard):
                children = child.winfo_children()
                if children:
                    lbl = children[0]
                    current = lbl.cget("text")
                    if current == "--":
                        lbl.config(text=fmt_duration_long(summary["total"]))
                    else:
                        pass

        # Manually set stat values
        stats = summary_frame.winfo_children()
        if len(stats) >= 2:
            for widget in stats[0].winfo_children():
                if isinstance(widget, tk.Label):
                    widget.config(text=fmt_duration_long(summary["total"]))
            for widget in stats[1].winfo_children():
                if isinstance(widget, tk.Label):
                    widget.config(text=f"{summary['count']} 次")

    def _on_close(self):
        if self._running:
            ok = messagebox.askokcancel("退出", "正在计时中，确定要退出吗？\n当前会话将自动保存。")
            if not ok:
                return
            self._on_stop()
        self._root.destroy()

    def run(self):
        self._root.mainloop()


# ============================================================
# 入口
# ============================================================
if __name__ == "__main__":
    FocusTimer().run()
