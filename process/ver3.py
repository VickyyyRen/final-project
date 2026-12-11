import uuid
import os
import json
import tkinter as tk
import requests
import sys
import threading
from tkinter import simpledialog
from tkinter import ttk, filedialog, messagebox
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import List, Dict, Tuple
from collections import Counter

try:
    import pdfplumber
except ImportError:
    pdfplumber = None

try:
    import pymupdf as fitz  # 推荐的新版写法
except ImportError:
    try:
        import fitz  # 兼容旧版
    except ImportError:
        fitz = None

# ================== 数据模型 ==================
def new_id() -> str:
    return uuid.uuid4().hex[:8]

@dataclass
class Node:
    id: str = field(default_factory=new_id)
    title: str = "新节点"
    content: str = ""
    children: List["Node"] = field(default_factory=list)
    collapsed: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title, "content": self.content,
            "collapsed": self.collapsed, "children": [c.to_dict() for c in self.children],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Node":
        return cls(
            id=data.get("id", new_id()), title=data.get("title", ""),
            content=data.get("content", ""), collapsed=bool(data.get("collapsed", False)),
            children=[cls.from_dict(c) for c in data.get("children", [])],
        )

    def walk_all(self):
        yield self
        for child in self.children:
            yield from child.walk_all()

    def walk_visible(self):
        yield self
        if not self.collapsed:
            for child in self.children:
                yield from child.walk_visible()

    def find(self, node_id: str):
        for node in self.walk_all():
            if node.id == node_id:
                return node
        return None

    def find_parent(self, node_id: str):
        for node in self.walk_all():
            for child in node.children:
                if child.id == node_id:
                    return node
        return None

    def remove_node(self, node_id: str) -> bool:
        parent = self.find_parent(node_id)
        if parent is None:
            return False
        parent.children = [c for c in parent.children if c.id != node_id]
        return True

@dataclass
class Card:
    id: str = field(default_factory=new_id)
    node_id: str = ""
    front: str = ""
    back: str = ""
    easiness: float = 2.5
    interval: int = 0
    repetitions: int = 0
    due: str = field(default_factory=lambda: date.today().isoformat())
    is_completed: bool = False  # 是否永久完成

    def to_dict(self) -> dict:
        return {
            "id": self.id, "node_id": self.node_id, "front": self.front, "back": self.back,
            "easiness": self.easiness, "interval": self.interval, "repetitions": self.repetitions, 
            "due": self.due, "is_completed": self.is_completed,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Card":
        return cls(
            id=data.get("id", new_id()), node_id=data.get("node_id", ""), front=data.get("front", ""),
            back=data.get("back", ""), easiness=float(data.get("easiness", 2.5)),
            interval=int(data.get("interval", 0)), repetitions=int(data.get("repetitions", 0)),
            due=data.get("due", date.today().isoformat()),
            is_completed=bool(data.get("is_completed", False)),
        )

def compute_layout(root: Node, x0: int = 60, y0: int = 60, dx: int = 240, dy: int = 80):
    positions: Dict[str, Tuple[float, float]] = {}
    edges: List[Tuple[str, str]] = []
    next_y = [y0]

    def rec(node: Node, depth: int) -> float:
        x = x0 + depth * dx
        if node.collapsed or not node.children:
            y = next_y[0]
            next_y[0] += dy
        else:
            child_ys = []
            for child in node.children:
                child_y = rec(child, depth + 1)
                child_ys.append(child_y)
                edges.append((node.id, child.id))
            y = (child_ys[0] + child_ys[-1]) / 2
        positions[node.id] = (x, y)
        return y

    rec(root, 0)
    return positions, edges

# ================== PDF 提取 ==================
def generate_mindmap_from_text_with_ai(text: str, filename: str, language: str = "English") -> Node:
    prompt = f"""
    You are an expert study assistant. Summarize the following text into a hierarchical mind map outline.

    [Instruction on Content / Organization]  
    
    [CRITICAL INSTRUCTION] 
    You MUST output the node titles in **{language}** ONLY. 
    Do NOT use Chinese unless the target language is Chinese. 
    Translate all concepts into {language}.

    You must strictly output in valid JSON format without any markdown formatting or other text. 
    Format exactly like this:
    {{"title": "Document Title", "children": [{{"title": "Heading 1", "children": [{{"title": "Subheading 1"}}]}}]}}
    
    Text to summarize:
    {text[:4000]}
    """
    try:
        response = requests.post("http://localhost:11434/api/generate", json={
            "model": "qwen2.5",
            "prompt": prompt,
            "stream": False,
            "format": "json"
        }, timeout=120)
        
        response.raise_for_status()
        result = response.json()
        ai_text = result["response"]
        data = json.loads(ai_text)
        
        def dict_to_node(d: dict) -> Node:
            node = Node(title=d.get("title", "AI节点"))
            for child_data in d.get("children", []):
                node.children.append(dict_to_node(child_data))
            return node
            
        root = dict_to_node(data)
        root.title = filename
        return root
    except Exception as e:
        return Node(title=filename, content=f"AI 生成失败，请确保本地 Ollama 正在运行并已下载模型。错误: {e}")

def translate_mindmap_with_ai(root: Node, target_lang: str) -> Node:
    """用本地 Ollama 把现有导图的标题/内容翻译成目标语言，保留结构。"""
    nodes = list(root.walk_all())
    BATCH_SIZE = 20  # 分批，避免长上下文超时
    for start in range(0, len(nodes), BATCH_SIZE):
        batch = nodes[start:start + BATCH_SIZE]
        payload = {
            "titles":   [n.title for n in batch],
            "contents": [n.content for n in batch],
        }
        prompt = f"""You are a professional translator.
Translate the following mind-map data into {target_lang}.
Return ONLY valid JSON with the SAME structure (same keys, same list length).
Rules:
- Translate each title and content into {target_lang}.
- If a title/content is empty, keep it empty.
- Do NOT add or remove items.
- Do NOT add text outside the JSON.

Input JSON:
{json.dumps(payload, ensure_ascii=False)}

Output format:
{{"titles": ["...", ...], "contents": ["...", ...]}}
"""
        try:
            response = requests.post(
                "http://localhost:11434/api/generate",
                json={"model": "qwen2.5", "prompt": prompt,
                      "stream": False, "format": "json"},
                timeout=180,
            )
            response.raise_for_status()
            result = json.loads(response.json()["response"])
        except Exception as e:
            raise RuntimeError(f"翻译第 {start // BATCH_SIZE + 1} 批失败：{e}")
        new_titles = result.get("titles") or []
        new_contents = result.get("contents") or []
        for i, node in enumerate(batch):
            if i < len(new_titles) and new_titles[i]:
                node.title = new_titles[i]
            if i < len(new_contents):
                node.content = new_contents[i]
    return root

def extract_pdf(path: str) -> Node:
    filename = os.path.basename(path)
    
    if fitz:
        try:
            doc = fitz.open(path)
            toc = doc.get_toc()
            if toc:
                formatted_toc = [{"level": item[0], "title": item[1], "page": item[2]} for item in toc]
                return _from_toc(formatted_toc, filename)
            text_content = ""
            for page in doc:
                text_content += page.get_text()
            if len(text_content.strip()) < 50:
                return Node(title=filename, content="文档可能为纯图片或PPT，无法提取有效文本。")
        except Exception:
            pass

    if pdfplumber is None:
        return Node(title=filename, content="未安装 pdfplumber 或 PyMuPDF，请先安装。")
    
    try:
        with pdfplumber.open(path) as pdf:
            toc = None
            try:
                toc = pdf.toc
            except Exception:
                toc = None
            if toc:
                return _from_toc(toc, filename)
            return _from_font_sizes(pdf, filename)
    except Exception as exc:
        return Node(title=filename, content=f"解析 PDF 失败：{exc}")

def _from_toc(toc, filename: str) -> Node:
    root = Node(title=filename)
    stack = [(0, root)]
    for item in toc:
        level = int(item.get("level", 1))
        title = (item.get("title") or "").strip()
        if not title:
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent = stack[-1][1] if stack else root
        node = Node(title=title)
        parent.children.append(node)
        stack.append((level, node))
    if not root.children:
        root.content = "PDF 有书签，但未能建立层级。"
    return root

def _from_font_sizes(pdf, filename: str) -> Node:
    lines = []
    for page_no, page in enumerate(pdf.pages, start=1):
        chars = page.chars
        if not chars:
            continue
        chars_sorted = sorted(chars, key=lambda c: (round(c.get("top", 0), 1), c.get("x0", 0)))
        current = []
        current_top = None
        for ch in chars_sorted:
            top = ch.get("top", 0)
            if current_top is None or abs(top - current_top) <= 2.5:
                current.append(ch)
                if current_top is None:
                    current_top = top
            else:
                line = _make_line(current, page_no)
                if line["text"]:
                    lines.append(line)
                current = [ch]
                current_top = top
        if current:
            line = _make_line(current, page_no)
            if line["text"]:
                lines.append(line)

    if not lines:
        return Node(title=filename, content="未提取到文字。")

    size_counter = Counter()
    for line in lines:
        size_counter[round(line["size"], 1)] += len(line["text"])

    body_size = size_counter.most_common(1)[0][0]
    heading_lines = [line for line in lines if line["size"] >= body_size * 1.12 and len(line["text"]) <= 120]

    if not heading_lines:
        text = "\n".join(line["text"] for line in lines[:80])
        return Node(title=filename, content=text[:5000])

    sizes = sorted({round(line["size"], 1) for line in heading_lines}, reverse=True)
    size_level = {size: index + 1 for index, size in enumerate(sizes)}

    root = Node(title=filename)
    stack = [(0, root)]
    for line in heading_lines:
        level = size_level[round(line["size"], 1)]
        title = line["text"].strip()
        if not title:
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent = stack[-1][1] if stack else root
        node = Node(title=title)
        parent.children.append(node)
        stack.append((level, node))
    return root

def _make_line(chars, page_no: int) -> dict:
    text = "".join(c.get("text", "") for c in chars).strip()
    sizes = [c.get("size", 0) for c in chars]
    size = sum(sizes) / len(sizes) if sizes else 0
    top = min(c.get("top", 0) for c in chars)
    return {"text": text, "size": size, "top": top, "page": page_no}

# ================== 图形界面 ==================
class MindMapApp:
    def __init__(self, root):
        self.root = root
        self.root.title("PDF 思维导图 + 闪卡")
        self.root.geometry("1200x760")
        self.doc_root = Node(title="新建导图", content="")
        self.selected_id = self.doc_root.id
        self.cards = []
        self.positions = {}
        self.edges = []
        self.review_queue = []
        self.current_card = None
        self.answer_shown = False
        self.zoom = 1.0
        self.ZOOM_MIN = 0.3
        self.ZOOM_MAX = 2.5
        self.ZOOM_STEP = 1.15
        self.base_family = "PingFang SC"
        self._drag_start = None

        self._build_ui()
        self.redraw()
        self.refresh_card_tree()
        self.select_node(self.doc_root.id)

    def _build_ui(self):
        toolbar = ttk.Frame(self.root)
        toolbar.pack(side=tk.TOP, fill=tk.X, padx=4, pady=4)
        ttk.Button(toolbar, text="从 PDF 生成", command=self.from_pdf_ai).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="新建空白", command=self.new_blank).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="打开项目", command=self.open_project).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="保存项目", command=self.save_project).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="刷新画布", command=self.redraw).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="＋", width=3, command=lambda: self._zoom_center(self.ZOOM_STEP)).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="－", width=3, command=lambda: self._zoom_center(1 / self.ZOOM_STEP)).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="100%", command=self._reset_zoom).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="翻译导图", command=self.translate_map).pack(side=tk.LEFT, padx=2)
        
        ttk.Label(toolbar, text="AI 输出语言:").pack(side=tk.LEFT, padx=(10, 2))
        self.ai_lang_var = tk.StringVar(value="English")
        lang_combo = ttk.Combobox(
            toolbar, textvariable=self.ai_lang_var, 
            values=["English", "中文", "日本語", "Français", "Deutsch"], 
            width=10, state="readonly"
        )
        lang_combo.pack(side=tk.LEFT, padx=2)

        main = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        main.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        self.main_paned = main

        # ---- 加载进度条 ----
        self.progress_frame = ttk.Frame(self.root)
        self.progress_var = tk.DoubleVar(value=0)
        self.progress_bar = ttk.Progressbar(
            self.progress_frame, variable=self.progress_var,
            mode="indeterminate", length=260)
        self.progress_bar.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.progress_label = ttk.Label(self.progress_frame, text="", width=36)
        self.progress_label.pack(side=tk.LEFT, padx=6)

        left = ttk.Frame(main)
        right = ttk.Frame(main)
        main.add(left, weight=3)
        main.add(right, weight=2)

        def set_initial_pane_size():
            self.root.update_idletasks()
            total_width = self.main_paned.winfo_width()
            if total_width > 0:
                self.main_paned.sashpos(0, int(total_width * 0.6))
        self.root.after(100, set_initial_pane_size)

        canvas_frame = ttk.Frame(left)
        canvas_frame.pack(fill=tk.BOTH, expand=True)
        self.canvas = tk.Canvas(canvas_frame, bg="#fafafa", highlightthickness=0,
                                xscrollincrement=20, yscrollincrement=20)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        y_scroll = ttk.Scrollbar(canvas_frame, orient=tk.VERTICAL, command=self.canvas.yview)
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll = ttk.Scrollbar(canvas_frame, orient=tk.HORIZONTAL, command=self.canvas.xview)
        x_scroll.grid(row=1, column=0, sticky="ew")
        self.canvas.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)
        canvas_frame.rowconfigure(0, weight=1)
        canvas_frame.columnconfigure(0, weight=1)

        # ---- 滚轮 / 触控板 ----
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)                       
        self.canvas.bind("<Shift-MouseWheel>", self._on_mousewheel)                 
        self.canvas.bind("<Button-4>", lambda e: self._on_mousewheel_linux(e, True))
        self.canvas.bind("<Button-5>", lambda e: self._on_mousewheel_linux(e, False))
        
        try:
            self.canvas.bind("<Magnify>", self._on_magnify)
        except tk.TclError:
            pass

        self.root.bind("<Control-plus>",  lambda e: self._zoom_center(self.ZOOM_STEP))
        self.root.bind("<Control-equal>", lambda e: self._zoom_center(self.ZOOM_STEP))
        self.root.bind("<Control-minus>", lambda e: self._zoom_center(1 / self.ZOOM_STEP))
        self.root.bind("<Control-0>",     lambda e: self._reset_zoom())
        self.root.bind("<Command-plus>",  lambda e: self._zoom_center(self.ZOOM_STEP))
        self.root.bind("<Command-equal>", lambda e: self._zoom_center(self.ZOOM_STEP))
        self.root.bind("<Command-minus>", lambda e: self._zoom_center(1 / self.ZOOM_STEP))
        self.root.bind("<Command-0>",     lambda e: self._reset_zoom())
        self.root.bind("<Command-f>", self._show_search_dialog)
        self.root.bind("<Control-f>", self._show_search_dialog)
        self.root.bind("<Command-F>", self._show_search_dialog)
        self.root.bind("<Control-F>", self._show_search_dialog)

        # ---- 拖拽平移 ----
        self.canvas.bind("<ButtonPress-1>",   self._on_canvas_press)
        self.canvas.bind("<B1-Motion>",       self._on_canvas_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_canvas_release)
        if sys.platform != "darwin":
            self.canvas.bind("<ButtonPress-2>",   self._on_canvas_press_middle)
            self.canvas.bind("<B2-Motion>",       self._on_canvas_motion)
            self.canvas.bind("<ButtonRelease-2>", self._on_canvas_release)

        # ---- 右键菜单 ----
        self._build_node_context_menu()
        self.canvas.bind("<Button-3>", self._on_canvas_right_click)
        if sys.platform == "darwin":
            self.canvas.bind("<Button-2>", self._on_canvas_right_click)

        self.notebook = ttk.Notebook(right)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        self.tab_edit = ttk.Frame(self.notebook)
        self.tab_cards = ttk.Frame(self.notebook)
        self.tab_review = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_edit, text="节点编辑")
        self.notebook.add(self.tab_cards, text="卡片")
        self.notebook.add(self.tab_review, text="卡片复习")
        self._build_edit_tab()
        self._build_cards_tab()
        self._build_review_tab()

    def _extract_pdf_text(self, path: str) -> str:
        text = ""
        if fitz:
            doc = fitz.open(path)
            for page in doc:
                text += page.get_text()
            doc.close()
        elif pdfplumber:
            with pdfplumber.open(path) as pdf:
                for page in pdf.pages:
                    pt = page.extract_text()
                    if pt:
                        text += pt + "\n"
        else:
            raise RuntimeError("请先安装 PyMuPDF 或 pdfplumber 以读取文本。")
        return text

    def from_pdf_ai(self):
        path = filedialog.askopenfilename(title="选择 PDF", filetypes=[("PDF", "*.pdf")])
        if not path: return
        filename = os.path.basename(path)
        target_lang = self.ai_lang_var.get()

        self._show_progress(f"正在调用本地 AI（{target_lang}）...")

        def worker():
            try:
                text = self._extract_pdf_text(path)
            except Exception as e:
                err = str(e)
                self.root.after(0, lambda err=err: self._ai_done(None, f"读取 PDF 文本失败: {err}"))
                return
            if len(text.strip()) < 50:
                self.root.after(0, lambda: self._ai_done(None, "提取到的文本过少，AI 无法有效总结。"))
                return
            node = generate_mindmap_from_text_with_ai(text, filename, target_lang)
            self.root.after(0, lambda n=node: self._ai_done(n, None))

        threading.Thread(target=worker, daemon=True).start()

    def _ai_done(self, node, error):
        self._hide_progress()
        if error:
            messagebox.showerror("错误", error)
            return
        if node is None:
            messagebox.showerror("错误", "AI 返回为空。")
            return
        if node.content and "AI 生成失败" in node.content:
            messagebox.showerror("AI 失败", node.content)
            return

        self.doc_root = node
        self.cards = []
        self.selected_id = self.doc_root.id
        self.redraw()
        self.refresh_card_tree()
        self.select_node(self.doc_root.id)
        messagebox.showinfo("完成", "AI 导图生成完毕！")

    def _build_edit_tab(self):
        ttk.Label(self.tab_edit, text="标题").pack(anchor="w", padx=8, pady=(10, 0))
        self.title_var = tk.StringVar()
        self.title_entry = ttk.Entry(self.tab_edit, textvariable=self.title_var)
        self.title_entry.pack(fill=tk.X, padx=8, pady=4)
        
        ttk.Label(self.tab_edit, text="内容").pack(anchor="w", padx=8, pady=(6, 0))
        self.content_text = tk.Text(self.tab_edit, height=10, wrap=tk.WORD)
        self.content_text.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        btn_frame = ttk.Frame(self.tab_edit)
        btn_frame.pack(fill=tk.X, padx=8, pady=6)

        ttk.Button(btn_frame, text="应用修改", command=self.apply_node_edit).grid(row=0, column=0, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="添加子节点", command=self.add_child_node).grid(row=0, column=1, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="添加同级", command=self.add_sibling_node).grid(row=0, column=2, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="删除节点", command=self.delete_selected).grid(row=1, column=0, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="折叠/展开", command=self.toggle_collapse).grid(row=1, column=1, columnspan=2, padx=2, pady=4, sticky="ew")

        btn_frame.columnconfigure(0, weight=1)
        btn_frame.columnconfigure(1, weight=1)
        btn_frame.columnconfigure(2, weight=1)

    def _show_progress(self, text="处理中..."):
        self.progress_label.config(text=text)
        self.progress_var.set(0)
        self.progress_frame.pack(side=tk.TOP, fill=tk.X, padx=4,
                                 pady=(0, 4), before=self.main_paned)
        self.progress_bar.start(12)
        self.root.update_idletasks()

    def _hide_progress(self):
        try:
            self.progress_bar.stop()
        except Exception:
            pass
        self.progress_frame.pack_forget()

    def _build_cards_tab(self):
        # 1. 创建一个外层 Frame，用来放 Treeview 和 滚动条
        tree_frame = ttk.Frame(self.tab_cards)
        tree_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        # 2. 创建 Treeview
        self.card_tree = ttk.Treeview(tree_frame, columns=("front", "due", "reps"), show="headings", height=14)
        
        self.card_tree.heading("front", text="卡片正面", anchor=tk.CENTER)
        self.card_tree.heading("due", text="到期日", anchor=tk.CENTER)
        self.card_tree.heading("reps", text="复习次数", anchor=tk.CENTER)
        
        # 3. 调整列宽：调小初始宽度，保证三列都能放下；并设置最小宽度
        self.card_tree.column("front", width=180, minwidth=80, anchor=tk.W, stretch=True)
        self.card_tree.column("due", width=80, minwidth=70, anchor=tk.CENTER, stretch=True)
        self.card_tree.column("reps", width=70, minwidth=60, anchor=tk.CENTER, stretch=True)
        
        # 4. 添加垂直滚动条
        y_scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.card_tree.yview)
        self.card_tree.configure(yscrollcommand=y_scroll.set)
        
        # 5. 布局
        self.card_tree.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        self.card_tree.bind("<Double-1>", lambda event: self.edit_card())
        
        # === 下面是按钮区域，保持原样 ===
        btn_frame = ttk.Frame(self.tab_cards)
        btn_frame.pack(fill=tk.X, padx=8, pady=6)
        
        ttk.Button(btn_frame, text="Card from Node", command=self.make_card_from_selected).grid(row=0, column=0, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="Blank Card", command=self.create_blank_card).grid(row=0, column=1, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="Edit Card", command=self.edit_card).grid(row=0, column=2, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="Delete Card", command=self.delete_selected_card).grid(row=1, column=0, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="Jump to Node", command=self.jump_to_card_node).grid(row=1, column=1, columnspan=2, padx=2, pady=4, sticky="ew")
        
        btn_frame.columnconfigure(0, weight=1)
        btn_frame.columnconfigure(1, weight=1)
        btn_frame.columnconfigure(2, weight=1)

    def _build_review_tab(self):
        self.review_front_var = tk.StringVar(value="点击“开始复习”")
        ttk.Label(self.tab_review, textvariable=self.review_front_var, wraplength=360, font=("Arial", 12)).pack(anchor="w", padx=10, pady=10)
        self.review_back_text = tk.Text(self.tab_review, height=10, wrap=tk.WORD, state=tk.DISABLED)
        self.review_back_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)
        
        btn_frame = ttk.Frame(self.tab_review)
        btn_frame.pack(fill=tk.X, padx=10, pady=6)
        ttk.Button(btn_frame, text="开始复习", command=self.start_review).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_frame, text="显示答案", command=self.show_answer).pack(side=tk.LEFT, padx=2)
        
        # 替换原评分的两个大按钮
        action_frame = ttk.Frame(self.tab_review)
        action_frame.pack(fill=tk.X, padx=10, pady=10)
        
        ttk.Button(action_frame, text="下次继续复习", command=self.review_next_time).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))
        ttk.Button(action_frame, text="永久完成复习", command=self.review_complete).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))

        self.review_status_var = tk.StringVar(value="")
        ttk.Label(self.tab_review, textvariable=self.review_status_var).pack(anchor="w", padx=10, pady=6)

    def redraw(self):
        self.canvas.delete("all")
        self.positions, self.edges = compute_layout(self.doc_root)
        z = self.zoom
        line_w = max(1, int(round(2 * z)))

        for parent_id, child_id in self.edges:
            if parent_id not in self.positions or child_id not in self.positions:
               continue
            x1, y1 = self.positions[parent_id]; x1, y1 = x1 * z, y1 * z
            x2, y2 = self.positions[child_id]; x2, y2 = x2 * z, y2 * z
            self.canvas.create_line(x1 + 90 * z, y1, x2 - 90 * z, y2,
                                    fill="#b0b0b0", width=line_w, smooth=True)

        node_font_size = max(6, int(round(10 * z)))
        mark_font_size = max(7, int(round(12 * z)))

        for node in self.doc_root.walk_visible():
            if node.id not in self.positions:
                continue
            x, y = self.positions[node.id]; x, y = x * z, y * z
            w, h = 180 * z, 50 * z
            fill = "#fff3bf" if node.id == self.selected_id else "#ffffff"
            outline = "#d4a017" if node.id == self.selected_id else "#888888"
            tag = f"node:{node.id}"
            self.canvas.create_rectangle(x - w / 2, y - h / 2, x + w / 2, y + h / 2,
                                        fill=fill, outline=outline,
                                        width=max(1, int(round(2 * z))), tags=(tag, "node"))
            display = node.title if len(node.title) <= 20 else node.title[:19] + "…"
            self.canvas.create_text(x, y, text=display, width=w - 20 * z,
                                    font=(self.base_family, node_font_size), tags=(tag, "node"))
            if node.children:
                mark = "+" if node.collapsed else "−"
                mark_tag = f"mark:{node.id}"
                self.canvas.create_text(x + w / 2 - 10 * z, y - h / 2 + 10 * z,
                                        text=mark, font=("Arial", mark_font_size, "bold"),
                                        tags=(tag, mark_tag, "node", "mark"),)

        self.canvas.tag_bind("node", "<Button-1>", self.on_canvas_click)
        self.canvas.tag_bind("node", "<Double-Button-1>", self.on_canvas_double_click)

        bbox = self.canvas.bbox("all")
        if bbox:
            self.canvas.configure(scrollregion=(bbox[0] - 60, bbox[1] - 60,
                                                bbox[2] + 60, bbox[3] + 60))
        else:
            self.canvas.configure(scrollregion=(0, 0, 800, 600))

    def translate_map(self):
        if not self.doc_root or not self.doc_root.children:
            messagebox.showinfo("提示", "导图为空，无需翻译。")
            return
        target_lang = self.ai_lang_var.get()
        self._show_progress(f"正在翻译导图为 {target_lang}...")

        def worker():
            try:
                translate_mindmap_with_ai(self.doc_root, target_lang)
                self.root.after(0, lambda: self._translate_done(None))
            except Exception as e:
                err = str(e)
                self.root.after(0, lambda err=err: self._translate_done(err))

        threading.Thread(target=worker, daemon=True).start()

    def _translate_done(self, error):
        self._hide_progress()
        if error:
            messagebox.showerror("翻译失败", error)
            return
        self._sync_cards_from_nodes()
        self.redraw()
        self.refresh_card_tree()
        self.select_node(self.selected_id)
        messagebox.showinfo("完成", "翻译完成！")

    def _sync_cards_from_nodes(self):
        """翻译/编辑后把关联卡片的正面/背面同步成新标题/内容。"""
        for card in self.cards:
            node = self.doc_root.find(card.node_id) if card.node_id else None
            if node:
                card.front = node.title
                card.back = node.content.strip() or (
                    "；".join(c.title for c in node.children) or "（此节点没有内容）")

    def _delta_to_units(self, delta: int) -> int:
        if delta == 0: return 0
        raw = -delta
        units = raw // 40 if abs(raw) >= 120 else raw
        if units == 0: units = -1 if raw > 0 else 1
        return max(-4, min(4, int(units)))

    def _on_mousewheel(self, event):
        ctrl  = bool(event.state & 0x4)
        shift = bool(event.state & 0x1)
        cmd   = bool(event.state & 0x8) or bool(event.state & 0x10)
        
        if ctrl or cmd:
            if sys.platform == "darwin" and abs(event.delta) < 10:
                factor = 1.0 + (event.delta * 0.02)
            else:
                factor = self.ZOOM_STEP if event.delta > 0 else 1 / self.ZOOM_STEP
            self._zoom_at(event.x, event.y, factor)
        elif shift:
            self.canvas.xview_scroll(self._delta_to_units(event.delta), "units")
        else:
            self.canvas.yview_scroll(self._delta_to_units(event.delta), "units")

    def _on_mousewheel_linux(self, event, up: bool):
        direction = 120 if up else -120
        if event.state & 0x4:
            factor = self.ZOOM_STEP if up else 1 / self.ZOOM_STEP
            self._zoom_at(event.x, event.y, factor)
        elif event.state & 0x1:
            self.canvas.xview_scroll(self._delta_to_units(direction), "units")
        else:
            self.canvas.yview_scroll(self._delta_to_units(direction), "units")

    def _on_magnify(self, event):
        factor = 1.0 + event.delta
        factor = max(0.85, min(1.15, factor))
        self._zoom_at(event.x, event.y, factor)

    def _hit_node(self, x, y):
        cx = self.canvas.canvasx(x)
        cy = self.canvas.canvasy(y)
        items = self.canvas.find_overlapping(cx - 2, cy - 2, cx + 2, cy + 2)
        for item in reversed(items):
            for tag in self.canvas.gettags(item):
                if tag.startswith("node:"):
                    return tag.split(":", 1)[1]
        return None

    def _on_canvas_press(self, event):
        if self._hit_node(event.x, event.y):
            self._drag_start = None
            return
        self._drag_start = (event.x, event.y)
        self.canvas.scan_mark(event.x, event.y)
        self.canvas.config(cursor="fleur")

    def _on_canvas_press_middle(self, event):
        self._drag_start = (event.x, event.y)
        self.canvas.scan_mark(event.x, event.y)
        self.canvas.config(cursor="fleur")

    def _on_canvas_motion(self, event):
        if self._drag_start is not None:
            self.canvas.scan_dragto(event.x, event.y, gain=1)

    def _on_canvas_release(self, event):
        if self._drag_start is not None:
            self._drag_start = None
            self.canvas.config(cursor="")

    def _zoom_center(self, factor):
        self._zoom_at(self.canvas.winfo_width() // 2,
                    self.canvas.winfo_height() // 2, factor)

    def _reset_zoom(self):
        self._zoom_at(self.canvas.winfo_width() // 2,
                    self.canvas.winfo_height() // 2,
                    1.0 / self.zoom)

    def _zoom_at(self, sx, sy, factor):
        old = self.zoom
        new = max(self.ZOOM_MIN, min(self.ZOOM_MAX, old * factor))
        if abs(new - old) < 1e-9: return
        k = new / old
        wx = self.canvas.canvasx(sx) * k
        wy = self.canvas.canvasy(sy) * k
        self.zoom = new
        self.redraw()
        self.root.update_idletasks()
        self._scroll_world_point_to_screen(wx, wy, sx, sy)

    def _scroll_world_point_to_screen(self, wx, wy, sx, sy):
        sr = self.canvas.cget("scrollregion")
        if not sr: return
        try:
            l, t, r, b = map(float, str(sr).split())
        except Exception:
            return
        total_w = max(1.0, r - l)
        total_h = max(1.0, b - t)
        fx = (wx - sx - l) / total_w
        fy = (wy - sy - t) / total_h
        self.canvas.xview_moveto(max(0.0, min(1.0, fx)))
        self.canvas.yview_moveto(max(0.0, min(1.0, fy)))

    def on_canvas_click(self, event):
        items = self.canvas.find_withtag("current")
        if not items:
            return
        # 1) 优先处理折叠标记点击
        for item_id in items:
            for tag in self.canvas.gettags(item_id):
                if tag.startswith("mark:"):
                    node_id = tag.split(":", 1)[1]
                    self.select_node(node_id)
                    node = self.doc_root.find(node_id)
                    if node and node.children:
                        node.collapsed = not node.collapsed
                        self.redraw()
                    return
        # 2) 再处理普通节点点击
        for item_id in items:
            for tag in self.canvas.gettags(item_id):
                if tag.startswith("node:"):
                    self.select_node(tag.split(":", 1)[1])
                    return

    def on_canvas_double_click(self, event):
        item_id = self.canvas.find_withtag("current")
        if not item_id: return
        for tag in self.canvas.gettags(item_id[0]):
            if tag.startswith("node:"):
                self.select_node(tag.split(":", 1)[1])
                self.title_entry.focus_set()
                self.title_entry.select_range(0, tk.END)
                return

    def node_address(self, node: Node) -> str:
        return f"node://{node.id}"

    def _copy_node_address(self):
        node = self.doc_root.find(self.selected_id)
        if not node: return
        addr = self.node_address(node)
        self.root.clipboard_clear()
        self.root.clipboard_append(addr)
        messagebox.showinfo("已复制", f"节点地址：{addr}\n\n在“跳转”对话框粘贴即可定位。")

    def resolve_address(self, addr: str):
        addr = (addr or "").strip()
        if not addr: return None
        if addr.startswith("node://"):
            return self.doc_root.find(addr[len("node://"):])
        n = self.doc_root.find(addr)
        if n: return n
        if "/" in addr:
            node = self.doc_root
            for part in [p.strip() for p in addr.split("/") if p.strip()]:
                node = next((c for c in node.children if c.title.strip() == part), None)
                if node is None: return None
            return node
        matches = [n for n in self.doc_root.walk_all() if n.title.strip() == addr]
        return matches[0] if matches else None

    def jump_to_node(self):
        addr = simpledialog.askstring(
            "跳转到节点",
            "输入节点地址：\n（支持 node://<id>、节点 ID、标题、或 '父/子/孙' 路径）",
            parent=self.root)
        if not addr: return
        node = self.resolve_address(addr)
        if not node:
            messagebox.showinfo("跳转", f"找不到节点：{addr}")
            return
        self._jump_to_node(node)

    def _jump_to_node(self, node):
        if not node: return
        self.expand_ancestors(node.id)
        self.redraw()
        self.select_node(node.id)
        self.center_node_in_view(node.id)
        self.notebook.select(self.tab_edit)

    def _show_search_dialog(self, event=None):
        # 防止重复打开多个搜索框
        if hasattr(self, "_search_win") and self._search_win.winfo_exists():
            self._search_win.lift()
            return

        self._search_win = tk.Toplevel(self.root)
        self._search_win.title("搜索节点")
        self._search_win.geometry("450x400")
        self._search_win.transient(self.root)
        self._search_win.grab_set()

        # 居中显示
        self.root.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - 225
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - 200
        self._search_win.geometry(f"+{x}+{y}")

        frame = ttk.Frame(self._search_win)
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        ttk.Label(frame, text="输入标题或内容关键字进行搜索 (支持实时):").pack(anchor="w")
        
        search_var = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=search_var)
        entry.pack(fill=tk.X, pady=(5, 10))
        entry.focus_set()

        # 结果列表
        list_frame = ttk.Frame(frame)
        list_frame.pack(fill=tk.BOTH, expand=True)
        
        lb = tk.Listbox(list_frame, height=15, font=("Arial", 11))
        scroll = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=lb.yview)
        lb.config(yscrollcommand=scroll.set)
        
        lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        results = []

        def do_search(*args):
            keyword = search_var.get().strip().lower()
            lb.delete(0, tk.END)
            results.clear()
            if not keyword:
                return
            
            # 遍历所有节点匹配
            for node in self.doc_root.walk_all():
                title = node.title.lower()
                content = node.content.lower()
                if keyword in title or keyword in content:
                    results.append(node)
                    display = node.title
                    if keyword not in title and keyword in content:
                        display += " [内容包含关键词]"
                    if len(display) > 40:
                        display = display[:37] + "..."
                    lb.insert(tk.END, display)
                    if len(results) >= 100: # 限制显示数量防卡顿
                        break

        search_var.trace_add("write", do_search)

        def select_result(event=None):
            sel = lb.curselection()
            if not sel:
                return
            node = results[sel[0]]
            self._search_win.destroy()
            self._jump_to_node(node)

        lb.bind("<Double-Button-1>", select_result)
        lb.bind("<Return>", select_result)
        # 输入框按回车：如果只有一个结果直接跳转，否则把焦点给列表
        entry.bind("<Return>", lambda e: select_result() if lb.size() == 1 else lb.focus_set())
        entry.bind("<Down>", lambda e: lb.focus_set() if lb.size() > 0 else None)
        
        self._search_win.bind("<Escape>", lambda e: self._search_win.destroy())
        
        def on_close():
            self._search_win.grab_release()
            self._search_win.destroy()
        self._search_win.protocol("WM_DELETE_WINDOW", on_close)

    def _build_node_context_menu(self):
        self.node_menu = tk.Menu(self.root, tearoff=0)
        self.node_menu.add_command(label="复制节点地址", command=self._copy_node_address)
        self.node_menu.add_command(
            label="跳转到该节点",
            command=lambda: self._jump_to_node(self.doc_root.find(self.selected_id)))

    def _on_canvas_right_click(self, event):
        node_id = self._hit_node(event.x, event.y)
        if node_id:
            self.select_node(node_id)
        try:
            self.node_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.node_menu.grab_release()

    def select_node(self, node_id):
        node = self.doc_root.find(node_id)
        if not node: return
        self.selected_id = node_id
        self.title_var.set(node.title)
        self.content_text.delete("1.0", tk.END)
        self.content_text.insert("1.0", node.content)
        self.redraw()

    def apply_node_edit(self):
        node = self.doc_root.find(self.selected_id)
        if not node: return
        node.title = self.title_var.get().strip() or "未命名节点"
        node.content = self.content_text.get("1.0", "end-1c")
        for card in self.cards:
            if card.node_id == node.id:
                card.front = node.title
                card.back = node.content.strip() or ("；".join(c.title for c in node.children) or "（此节点没有内容）")
        self.redraw()
        self.refresh_card_tree()

    def add_child_node(self):
        parent = self.doc_root.find(self.selected_id)
        if not parent: return
        child = Node(title="新子节点")
        parent.children.append(child)
        parent.collapsed = False
        self.selected_id = child.id
        self.redraw()
        self.select_node(child.id)

    def add_sibling_node(self):
        if self.selected_id == self.doc_root.id:
            messagebox.showinfo("提示", "根节点不能添加同级节点。")
            return
        parent = self.doc_root.find_parent(self.selected_id)
        if not parent: return
        new_node = Node(title="新同级节点")
        index = next((i for i, child in enumerate(parent.children) if child.id == self.selected_id), len(parent.children) - 1)
        parent.children.insert(index + 1, new_node)
        self.selected_id = new_node.id
        self.redraw()
        self.select_node(new_node.id)

    def delete_selected(self):
        if self.selected_id == self.doc_root.id:
            messagebox.showinfo("提示", "不能删除根节点。")
            return
        node = self.doc_root.find(self.selected_id)
        if not node: return
        if not messagebox.askyesno("确认", f"删除节点“{node.title}”及其所有子节点？"):
            return
        descendant_ids = {n.id for n in node.walk_all()}
        self.doc_root.remove_node(self.selected_id)
        self.cards = [card for card in self.cards if card.node_id not in descendant_ids]
        self.selected_id = self.doc_root.id
        self.redraw()
        self.refresh_card_tree()
        self.select_node(self.doc_root.id)

    def toggle_collapse(self):
        node = self.doc_root.find(self.selected_id)
        if not node: return
        node.collapsed = not node.collapsed
        self.redraw()

    def make_card_from_selected(self):
        node = self.doc_root.find(self.selected_id)
        if not node: return
        back = node.content.strip() or ("；".join(child.title for child in node.children) or "（此节点没有内容）")
        card = Card(node_id=node.id, front=node.title, back=back)
        self.cards.append(card)
        self.refresh_card_tree()
        self.card_tree.selection_set(card.id)
        self.notebook.select(self.tab_cards)

    def refresh_card_tree(self):
        for item in self.card_tree.get_children():
            self.card_tree.delete(item)
        for card in sorted(self.cards, key=lambda c: (c.due, c.front)):
            due_display = "已完成" if card.is_completed else card.due
            self.card_tree.insert("", "end", iid=card.id, values=(card.front[:50], due_display, card.repetitions))

    def delete_selected_card(self):
        selection = self.card_tree.selection()
        if not selection: return
        self.cards = [card for card in self.cards if card.id != selection[0]]
        self.refresh_card_tree()

    def jump_to_card_node(self):
        selection = self.card_tree.selection()
        if not selection: return
        card = next((c for c in self.cards if c.id == selection[0]), None)
        if card and self.doc_root.find(card.node_id):
            self.notebook.select(self.tab_edit)
            self.expand_ancestors(card.node_id)
            self.redraw()
            self.select_node(card.node_id)
            self.center_node_in_view(card.node_id)
        else:
            messagebox.showinfo("提示", "找不到对应节点。")

    def expand_ancestors(self, node_id):
        def find_path(node, target_id, path):
            if node.id == target_id:
                return path + [node]
            for child in node.children:
                res = find_path(child, target_id, path + [node])
                if res: return res
            return None
        
        path = find_path(self.doc_root, node_id, [])
        if path:
            for ancestor in path[:-1]:
                ancestor.collapsed = False

    def center_node_in_view(self, node_id):
        if node_id not in self.positions: return
        x, y = self.positions[node_id]
        x, y = x * self.zoom, y * self.zoom 
        scrollregion = self.canvas.cget("scrollregion")
        if not scrollregion: return
        coords = list(map(float, scrollregion.split()))
        s_left, s_top, s_right, s_bottom = coords[0], coords[1], coords[2], coords[3]
        total_w = s_right - s_left
        total_h = s_bottom - s_top
        self.root.update_idletasks()
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        rel_x = x - s_left
        rel_y = y - s_top
        target_left = rel_x - (cw / 2)
        target_top = rel_y - (ch / 2)
        fraction_x = target_left / total_w if total_w > 0 else 0
        fraction_y = target_top / total_h if total_h > 0 else 0
        fraction_x = max(0.0, min(1.0, fraction_x))
        fraction_y = max(0.0, min(1.0, fraction_y))
        self.canvas.xview_moveto(fraction_x)
        self.canvas.yview_moveto(fraction_y)

    def create_blank_card(self):
        card = Card(node_id="", front="新卡片", back="")
        self.cards.append(card)
        self.refresh_card_tree()
        self.card_tree.selection_set(card.id)
        self.edit_card()

    def edit_card(self):
        selection = self.card_tree.selection()
        if not selection: return
        card = next((c for c in self.cards if c.id == selection[0]), None)
        if not card: return

        win = tk.Toplevel(self.root)
        win.title("编辑卡片")
        win.geometry("400x350")
        win.transient(self.root)
        win.grab_set()

        ttk.Label(win, text="卡片正面 (问题)").pack(anchor="w", padx=10, pady=(10, 0))
        front_var = tk.StringVar(value=card.front)
        ttk.Entry(win, textvariable=front_var).pack(fill=tk.X, padx=10, pady=4)

        ttk.Label(win, text="卡片背面 (答案)").pack(anchor="w", padx=10, pady=(6, 0))
        back_text = tk.Text(win, height=10, wrap=tk.WORD)
        back_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)
        back_text.insert("1.0", card.back)

        def save_card():
            card.front = front_var.get().strip() or "未命名卡片"
            card.back = back_text.get("1.0", "end-1c")
            self.refresh_card_tree()
            win.destroy()

        ttk.Button(win, text="保存", command=save_card).pack(pady=10)

    def start_review(self):
        today = date.today().isoformat()
        # 过滤掉已完成的，只挑到期或逾期的
        due_cards = [card for card in self.cards if card.due <= today and not card.is_completed]
        if not due_cards:
            messagebox.showinfo("复习", "今天没有到期卡片（或已全部完成）。")
            return
        self.review_queue = sorted(due_cards, key=lambda c: c.due)
        self.current_card = None
        self.answer_shown = False
        self.next_review_card()

    def next_review_card(self):
        if not self.review_queue:
            self.current_card = None
            self.review_front_var.set("本轮复习完成！")
            self._set_back_text("")
            self.review_status_var.set("")
            return
        self.current_card = self.review_queue.pop(0)
        self.answer_shown = False
        self.review_front_var.set("正面：" + self.current_card.front)
        self._set_back_text("（点击“显示答案”）")
        self.review_status_var.set(f"本轮剩余 {len(self.review_queue)} 张，卡片到期日 {self.current_card.due}")

    def _set_back_text(self, text):
        self.review_back_text.configure(state=tk.NORMAL)
        self.review_back_text.delete("1.0", tk.END)
        self.review_back_text.insert("1.0", text)
        self.review_back_text.configure(state=tk.DISABLED)

    def show_answer(self):
        if self.current_card:
            self.answer_shown = True
            self._set_back_text(self.current_card.back)

    def review_next_time(self):
        if not self.current_card: return
            
        # 弹窗询问下次复习时间 (现在即使没点“显示答案”也能直接点)
        days_str = simpledialog.askstring(
            "设置复习间隔", 
            "请输入几天后再次复习（输入数字，例如 1 表示明天）：",
            parent=self.root
        )
        if days_str is None:  # 用户取消
            return
            
        try:
            days = int(days_str)
            if days < 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("错误", "请输入有效的正整数天数。")
            return
            
        # 更新卡片
        self.current_card.due = (date.today() + timedelta(days=days)).isoformat()
        self.current_card.repetitions += 1
        self.refresh_card_tree()
        self.next_review_card()

    def review_complete(self):
        if not self.current_card: return
            
        # 标记为永久完成 (现在即使没点“显示答案”也能直接点)
        self.current_card.is_completed = True
        self.current_card.repetitions += 1
        self.refresh_card_tree()
        self.next_review_card()

    def new_blank(self):
        if self.cards and not messagebox.askyesno("确认", "新建空白项目会清空当前导图和卡片，继续？"):
            return
        self.doc_root = Node(title="新建导图")
        self.cards = []
        self.selected_id = self.doc_root.id
        self.redraw()
        self.refresh_card_tree()
        self.select_node(self.doc_root.id)

    def save_project(self):
        path = filedialog.asksaveasfilename(
            title="保存项目", defaultextension=".json",
            filetypes=[("JSON", "*.json")])
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        data = {"root": self.doc_root.to_dict(),
                "cards": [card.to_dict() for card in self.cards]}
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        messagebox.showinfo("保存", f"已保存：\n{path}")

    def open_project(self):
        path = filedialog.askopenfilename(title="打开项目", filetypes=[("JSON", "*.json"), ("All files", "*.*")])
        if not path:
            return
        
        print(f"--- 准备打开文件: {path} ---")  # 调试信息
        
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            print("1. JSON 文件读取成功")
            
            if "root" not in data:
                raise ValueError("JSON 文件中缺少 'root' 字段")
                
            new_root = Node.from_dict(data["root"])
            print("2. 节点树 (Root) 解析成功")
            
            cards_data = data.get("cards", [])
            if not isinstance(cards_data, list):
                cards_data = []
            new_cards = [Card.from_dict(c) for c in cards_data if isinstance(c, dict)]
            print(f"3. 卡片解析成功 (共 {len(new_cards)} 张)")
            
        except Exception as exc:
            import traceback
            traceback.print_exc()  # 在终端打印详细的错误堆栈
            messagebox.showerror("打开失败", f"解析项目失败：{exc}")
            return

        # 更新界面数据
        self.doc_root = new_root
        self.cards = new_cards
        self.selected_id = self.doc_root.id
        self.review_queue = []
        self.current_card = None
        self.answer_shown = False
        
        self.redraw()
        self.refresh_card_tree()
        self.select_node(self.doc_root.id)
        print("4. 界面刷新成功")
        messagebox.showinfo("打开", f"已加载：{os.path.basename(path)}")

# ================== 主程序入口 ==================
if __name__ == "__main__":
    root = tk.Tk()
    app = MindMapApp(root)
    root.mainloop()