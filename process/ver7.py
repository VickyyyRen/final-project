import uuid
import os
import json
import tkinter as tk
import requests
import sys
import threading
from queue import Empty, SimpleQueue
from tkinter import simpledialog
from tkinter import ttk, filedialog, messagebox
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import List, Dict, Tuple

try:
    import pdfplumber
except ImportError:
    pdfplumber = None

try:
    import pymupdf as fitz  # Recommended new version
except ImportError:
    try:
        import fitz  # Compatible with old version
    except ImportError:
        fitz = None

# ================== Data Models ==================
def new_id() -> str:
    return uuid.uuid4().hex[:8]

@dataclass
class Node:
    id: str = field(default_factory=new_id)
    title: str = "New Node"
    content: str = ""
    node_type: str = "concept"          # "concept" or "example"
    children: List["Node"] = field(default_factory=list)
    collapsed: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title, "content": self.content,
            "node_type": self.node_type,
            "collapsed": self.collapsed, "children": [c.to_dict() for c in self.children],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Node":
        if not isinstance(data, dict):
            data = {}
        node_type = str(data.get("node_type", "concept")).lower()
        if node_type not in ("concept", "example"):
            node_type = "concept"
        # FIX: children 不是 list（如 dict / str）时兜底，避免遍历 key 字符导致子节点静默丢失
        raw_children = data.get("children", [])
        if not isinstance(raw_children, list):
            raw_children = []
        return cls(
            id=data.get("id") or new_id(), 
            title=str(data.get("title", "")),
            content=str(data.get("content", "")), 
            node_type=node_type,
            collapsed=bool(data.get("collapsed", False)),
            children=[cls.from_dict(c) for c in raw_children if isinstance(c, dict)],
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
    due: str = field(default_factory=lambda: date.today().isoformat())
    is_completed: bool = False
    # FIX: 补 repetitions 字段；否则 refresh_card_tree / review_next_time / review_complete
    #      都会 AttributeError 崩溃
    repetitions: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id, "node_id": self.node_id, "front": self.front, "back": self.back,
            "due": self.due, "is_completed": self.is_completed,
            "repetitions": self.repetitions,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Card":
        if not isinstance(data, dict):
            data = {}
        # FIX: due 是 null / 空串 / 非字符串时回退到今天，避免 str(None)="None"
        #      导致 "None" <= "2026-xx-xx" 永远成立（ASCII: 'N'(78) < '2'(50) 为假，
        #      但 "None" <= "9..." 为真）→ 卡片永久"到期"
        raw_due = data.get("due")
        due = raw_due if isinstance(raw_due, str) and raw_due.strip() else date.today().isoformat()
        raw_reps = data.get("repetitions", 0)
        try:
            reps = int(raw_reps)
        except (TypeError, ValueError):
            reps = 0
        return cls(
            id=data.get("id") or new_id(), 
            node_id=str(data.get("node_id", "")), 
            front=str(data.get("front", "")),
            back=str(data.get("back", "")), 
            due=due,
            is_completed=bool(data.get("is_completed", False)),
            repetitions=reps,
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

# ================== Color Utilities ==================
BRANCH_COLORS = [
    "#FFD54F",  # Yellow
    "#81C784",  # Green
    "#64B5F6",  # Blue
    "#F06292",  # Pink
    "#BA68C8",  # Purple
    "#FF8A65",  # Orange
    "#4DB6AC",  # Teal
    "#AED581",  # Light Green
    "#A1887F",  # Brown
    "#9575CD",  # Indigo
]

def lighten_color(hex_color: str, factor: float) -> str:
    """Mix with white. factor=0 original, factor=1 pure white."""
    factor = max(0.0, min(1.0, factor))
    hex_color = hex_color.lstrip("#")
    r = int(hex_color[0:2], 16)
    g = int(hex_color[2:4], 16)
    b = int(hex_color[4:6], 16)
    r = int(r + (255 - r) * factor)
    g = int(g + (255 - g) * factor)
    b = int(b + (255 - b) * factor)
    return f"#{r:02x}{g:02x}{b:02x}"

def compute_node_colors(root: Node) -> Dict[str, str]:
    colors: Dict[str, str] = {root.id: "#FFFFFF"}

    def rec(node: Node, base: str, depth_from_branch: int):
        if depth_from_branch == 0:
            colors[node.id] = base
        else:
            factor = min(0.90, depth_from_branch * 0.35)
            colors[node.id] = lighten_color(base, factor)
        for child in node.children:
            rec(child, base, depth_from_branch + 1)

    for i, child in enumerate(root.children):
        base = BRANCH_COLORS[i % len(BRANCH_COLORS)]
        rec(child, base, 0)
    return colors

# ================== PDF Extraction ==================
# FIX: 去掉原 try/except 吞异常；异常直接抛给 _start_ai_generation 统一处理。
#      不再用 content 里 "AI generation failed" 字符串判断失败（AI 摘要恰含此句会误判）。
def generate_mindmap_from_text_with_ai(text: str, filename: str,
                                       language: str = "English",
                                       progress_cb=None) -> Node:
    def report(msg):
        if progress_cb:
            try: progress_cb(msg)
            except: pass

    prompt = f"""
    You are an expert study assistant. Summarize the following text into a hierarchical mind map outline.
    
    [CRITICAL INSTRUCTION] 
    You MUST output the node titles in **{language}** ONLY. 
    Do NOT use Chinese unless the target language is Chinese. 
    Translate all concepts into {language}.

    [NODE TYPE - VERY IMPORTANT]
    For every node, include a "type" field whose value is exactly "concept" or "example".
    Classify each node based on its role relative to its immediate parent:
    - "concept":example" : a specific type, member, case, instance, illustration, or concrete
      application of its parent topic. A subtype counts as an example in this mind map,
      even if it could be considered a concept in another context.
    - A node can be an example of its parent and still have children of its own.
    - Label the document root "concept". Keep "concept" and "example" in English;
      translate titles to the requested output language.

    Examples of the intended relationship (for classification only):
    - Loop (concept) -> for loop (example), while loop (example).
    - Data structure (concept) -> list (example), dictionary (example).
    - Mammal (concept) -> dog (example), cat (example).
    - Sorting algorithm (concept) -> bubble sort (example), merge sort (example).
    Apply this parent-child reasoning across different subjects. Use only information
    supported by the source text; do not add the examples above unless they appear there.
    If a child explains a definition or general principle rather than naming a specific
    type or instance of its parent, classify it as "concept". If uncertain, use "concept".

    You must strictly output in valid JSON format without any markdown formatting or other text. 
    Format exactly like this:
    {{"title": "Document Title", "type": "concept", "children": [{{"title": "Heading 1", "type": "concept", "children": [{{"title": "Subheading 1", "type": "concept"}}, {{"title": "Example A", "type": "example"}}]}}]}}
    
    Text to summarize:
    {text[:4000]}
    """
    report("Step 2/4: Calling local AI...")
    response = requests.post("http://localhost:11434/api/generate", json={
        "model": "qwen2.5",
        "prompt": prompt,
        "stream": False,
        "format": "json"
    }, timeout=120)
    response.raise_for_status()

    report("Step 3/4: Parsing AI response...")
    result = response.json()
    ai_text = result["response"]
    data = json.loads(ai_text)

    report("Step 4/4: Building mind map...")
    def dict_to_node(d: dict) -> Node:
        raw_type = str(d.get("type", "concept")).strip().lower()
        node_type = raw_type if raw_type in ("concept", "example") else "concept"
        node = Node(title=d.get("title", "AI Node"), node_type=node_type)
        for child_data in d.get("children", []):
            if isinstance(child_data, dict):
                node.children.append(dict_to_node(child_data))
        return node

    root = dict_to_node(data)
    root.title = filename
    root.node_type = "concept"
    return root

# ================== GUI ==================
class MindMapApp:
    def __init__(self, root):
        self.root = root
        self.root.title("PDF Mind Map + Flashcards")
        self.root.geometry("1200x760")
        self.doc_root = Node(title="New Mind Map", content="")
        self.selected_id = self.doc_root.id
        self.cards = []
        self.positions = {}
        self.edges = []
        self.review_queue = []
        self.current_card = None
        self.zoom = 1.0
        self.ZOOM_MIN = 0.3
        self.ZOOM_MAX = 2.5
        self.ZOOM_STEP = 1.15
        self.base_family = "PingFang SC"
        self._drag_start = None
        self._ai_running = False

        self._build_ui()
        self.refresh_card_tree()
        self.select_node(self.doc_root.id)

        self.root.after(1000, self._auto_check_due_cards)

    def _build_ui(self):
        toolbar = ttk.Frame(self.root)
        toolbar.pack(side=tk.TOP, fill=tk.X, padx=4, pady=4)
        ttk.Button(toolbar, text="Generate from PDF", command=self.from_pdf_ai).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="New Blank", command=self.new_blank).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Open Project", command=self.open_project).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Save Project", command=self.save_project).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Refresh Canvas", command=self.redraw).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="＋", width=3, command=lambda: self._zoom_center(self.ZOOM_STEP)).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="－", width=3, command=lambda: self._zoom_center(1 / self.ZOOM_STEP)).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="100%", command=self._reset_zoom).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Jump", command=self.jump_to_node).pack(side=tk.LEFT, padx=2)

        main = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        main.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        self.main_paned = main

        # ---- Loading Progress Bar ----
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

        # ---- Scroll Wheel / Trackpad ----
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

        # ---- Panning ----
        self.canvas.bind("<ButtonPress-1>",   self._on_canvas_press)
        self.canvas.bind("<B1-Motion>",       self._on_canvas_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_canvas_release)
        if sys.platform != "darwin":
            self.canvas.bind("<ButtonPress-2>",   self._on_canvas_press_middle)
            self.canvas.bind("<B2-Motion>",       self._on_canvas_motion)
            self.canvas.bind("<ButtonRelease-2>", self._on_canvas_release)

        # ---- Context Menu ----
        self._build_node_context_menu()
        self.canvas.bind("<Button-3>", self._on_canvas_right_click)
        if sys.platform == "darwin":
            self.canvas.bind("<Button-2>", self._on_canvas_right_click)

        self.notebook = ttk.Notebook(right)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        self.tab_edit = ttk.Frame(self.notebook)
        self.tab_cards = ttk.Frame(self.notebook)
        self.tab_review = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_edit, text="Node Edit")
        self.notebook.add(self.tab_cards, text="Cards")
        self.notebook.add(self.tab_review, text="Review")
        self._build_edit_tab()
        self._build_cards_tab()
        self._build_review_tab()

    # FIX: 用 try/finally 确保 fitz 文档一定关闭；原来异常时 doc.close() 会被跳过
    def _extract_pdf_text(self, path: str) -> str:
        text = ""
        if fitz:
            doc = fitz.open(path)
            try:
                for page in doc:
                    text += page.get_text()
            finally:
                doc.close()
        elif pdfplumber:
            with pdfplumber.open(path) as pdf:
                for page in pdf.pages:
                    pt = page.extract_text()
                    if pt:
                        text += pt + "\n"
        else:
            raise RuntimeError("Please install PyMuPDF or pdfplumber to read text.")
        return text

    def from_pdf_ai(self):
        if self._ai_running:
            messagebox.showinfo("AI", "A mind map is already being generated.")
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("AI Generate Mind Map")
        dialog.geometry("420x240")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)

        file_path_var = tk.StringVar()
        lang_var = tk.StringVar(value="English")
        
        langs = ["English", "Chinese", "Spanish", "French", "German", "Japanese"]

        frame = ttk.Frame(dialog, padding=20)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="1. Select PDF file:").pack(anchor="w", pady=(0, 5))
        file_frame = ttk.Frame(frame)
        file_frame.pack(fill=tk.X, pady=(0, 15))
        file_entry = ttk.Entry(file_frame, textvariable=file_path_var, state="readonly")
        file_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        
        def browse_file():
            path = filedialog.askopenfilename(title="Select PDF", filetypes=[("PDF", "*.pdf")])
            if path:
                file_path_var.set(path)
                
        ttk.Button(file_frame, text="Browse...", command=browse_file).pack(side=tk.RIGHT)

        ttk.Label(frame, text="2. AI Output Language:").pack(anchor="w", pady=(0, 5))
        lang_combo = ttk.Combobox(frame, textvariable=lang_var, values=langs, state="readonly")
        lang_combo.pack(fill=tk.X, pady=(0, 20))

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X)
        
        def on_confirm():
            path = file_path_var.get()
            if not path:
                messagebox.showwarning("Warning", "Please select a PDF file first!", parent=dialog)
                return
            target_lang = lang_var.get()
            dialog.destroy()
            self._start_ai_generation(path, target_lang)
            
        ttk.Button(btn_frame, text="Cancel", command=dialog.destroy).pack(side=tk.RIGHT, padx=5)
        ttk.Button(btn_frame, text="Start Generation", command=on_confirm).pack(side=tk.RIGHT)

    def _start_ai_generation(self, path, target_lang):
        filename = os.path.basename(path)
        self._ai_running = True
        self._show_progress("Step 1/4: Reading PDF text...")
        messages = SimpleQueue()

        def worker():
            try:
                text = self._extract_pdf_text(path)
                if len(text.strip()) < 50:
                    raise ValueError("Extracted text is too short, AI cannot summarize effectively.")
                node = generate_mindmap_from_text_with_ai(
                    text, filename, target_lang,
                    progress_cb=lambda msg: messages.put(("progress", msg)))
                messages.put(("done", node))
            except Exception as exc:
                messages.put(("error", str(exc)))

        def poll():
            try:
                kind, value = messages.get_nowait()
            except Empty:
                self.root.after(80, poll)
                return
            if kind == "progress":
                self._update_progress(value)
                # Keep fast stages visible without blocking the worker or the UI.
                self.root.after(450, poll)
                return
            self._ai_running = False
            self._hide_progress()
            self._ai_done(value if kind == "done" else None,
                          value if kind == "error" else None)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(1500, poll)

    def _ai_done(self, node, error):
        if error:
            messagebox.showerror("Error", error)
            return
        if node is None:
            messagebox.showerror("Error", "AI returned empty response.")
            return

        if self.cards:
            if not messagebox.askyesno(
                "Confirm Replace",
                f"There are {len(self.cards)} card(s) attached to the current mind map.\n\n"
                "AI generation will replace the mind map and clear all cards.\n"
                "Continue?"):
                return

        self.doc_root = node
        self.cards = []
        self.selected_id = self.doc_root.id
        self.refresh_card_tree()
        self.select_node(self.doc_root.id)
        messagebox.showinfo("Success", "AI mind map generated successfully!")

    def _build_edit_tab(self):
        ttk.Label(self.tab_edit, text="Title").pack(anchor="w", padx=8, pady=(10, 0))
        self.title_var = tk.StringVar()
        self.title_entry = ttk.Entry(self.tab_edit, textvariable=self.title_var)
        self.title_entry.pack(fill=tk.X, padx=8, pady=4)
        
        type_frame = ttk.Frame(self.tab_edit)
        type_frame.pack(fill=tk.X, padx=8, pady=(4, 0))
        ttk.Label(type_frame, text="Node Type:").pack(side=tk.LEFT)
        self.node_type_var = tk.StringVar(value="concept")
        ttk.Radiobutton(type_frame, text="Concept (Box)", variable=self.node_type_var, value="concept").pack(side=tk.LEFT, padx=4)
        ttk.Radiobutton(type_frame, text="Example (Circle)", variable=self.node_type_var, value="example").pack(side=tk.LEFT, padx=4)

        ttk.Label(self.tab_edit, text="Content").pack(anchor="w", padx=8, pady=(6, 0))
        self.content_text = tk.Text(self.tab_edit, height=10, wrap=tk.WORD)
        self.content_text.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        
        btn_frame = ttk.Frame(self.tab_edit)
        btn_frame.pack(fill=tk.X, padx=8, pady=6)

        ttk.Button(btn_frame, text="Apply Changes", command=self.apply_node_edit).grid(row=0, column=0, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="Add Child", command=self.add_child_node).grid(row=0, column=1, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="Add Sibling", command=self.add_sibling_node).grid(row=0, column=2, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="Delete Node", command=self.delete_selected).grid(row=1, column=0, padx=2, pady=4, sticky="ew")
        ttk.Button(btn_frame, text="Toggle Collapse", command=self.toggle_collapse).grid(row=1, column=1, columnspan=2, padx=2, pady=4, sticky="ew")

        btn_frame.columnconfigure(0, weight=1)
        btn_frame.columnconfigure(1, weight=1)
        btn_frame.columnconfigure(2, weight=1)

    def _update_progress(self, text: str):
        try:
            self.progress_label.config(text=text)
            self.root.update_idletasks()
        except Exception:
            pass

    def _show_progress(self, text="Processing..."):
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
        self.card_tree = ttk.Treeview(self.tab_cards, columns=("front", "due", "reps"), show="headings", height=14)
        
        self.card_tree.heading("front", text="Card Front", anchor=tk.CENTER)
        self.card_tree.heading("due", text="Due Date", anchor=tk.CENTER)
        self.card_tree.heading("reps", text="Repetitions", anchor=tk.CENTER)
        
        self.card_tree.column("front", width=250, minwidth=100, anchor=tk.W, stretch=True)
        self.card_tree.column("due", width=120, minwidth=90, anchor=tk.CENTER, stretch=True)
        self.card_tree.column("reps", width=100, minwidth=80, anchor=tk.CENTER, stretch=True)
        
        self.card_tree.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        self.card_tree.bind("<Double-1>", lambda event: self.edit_card())
        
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
        self.review_front_var = tk.StringVar(value="Click 'Start Review'")
        ttk.Label(self.tab_review, textvariable=self.review_front_var, wraplength=360, font=("Arial", 12)).pack(anchor="w", padx=10, pady=10)
        self.review_back_text = tk.Text(self.tab_review, height=10, wrap=tk.WORD, state=tk.DISABLED)
        self.review_back_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)
        
        btn_frame = ttk.Frame(self.tab_review)
        btn_frame.pack(fill=tk.X, padx=10, pady=6)
        btn_frame.columnconfigure(0, weight=1, uniform="review_buttons")
        btn_frame.columnconfigure(1, weight=1, uniform="review_buttons")
        ttk.Button(btn_frame, text="Start Review", command=self.start_review).grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=4)
        ttk.Button(btn_frame, text="Show Answer", command=self.show_answer).grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=4)
        ttk.Button(btn_frame, text="Review Next Time", command=self.review_next_time).grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=4)
        ttk.Button(btn_frame, text="Complete Review", command=self.review_complete).grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=4)

        self.review_status_var = tk.StringVar(value="")
        ttk.Label(self.tab_review, textvariable=self.review_status_var).pack(anchor="w", padx=10, pady=6)

    def _auto_check_due_cards(self):
        today = date.today().isoformat()
        due_cards = [card for card in self.cards if card.due <= today and not card.is_completed]
        if due_cards:
            res = messagebox.askyesno("Review Reminder", f"You have {len(due_cards)} card(s) due for review today. Start now?")
            if res:
                self.notebook.select(self.tab_review)
                self.start_review()

    def redraw(self):
        self.canvas.delete("all")
        self.positions, self.edges = compute_layout(self.doc_root)
        z = self.zoom
        line_w = max(1, int(round(2 * z)))
        node_colors = compute_node_colors(self.doc_root)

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

            fill = node_colors.get(node.id, "#FFFFFF")
            is_selected = (node.id == self.selected_id)
            outline = "#E53935" if is_selected else "#666666"
            outline_width = max(2, int(round(3 * z))) if is_selected else max(1, int(round(1.5 * z)))

            tag = f"node:{node.id}"
            x1, y1, x2, y2 = x - w / 2, y - h / 2, x + w / 2, y + h / 2

            if node.node_type == "example":
                self.canvas.create_oval(x1, y1, x2, y2, fill=fill, outline=outline, width=outline_width, tags=(tag, "node"))
            else:
                self.canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline=outline, width=outline_width, tags=(tag, "node"))

            display = node.title if len(node.title) <= 20 else node.title[:19] + "…"
            self.canvas.create_text(x, y, text=display, width=w - 20 * z, font=(self.base_family, node_font_size), tags=(tag, "node"))

            if node.children:
                mark = "+" if node.collapsed else "−"
                bx, by = x + w / 2, y - h / 2
                r = max(8, 10 * z)
                toggle_tag = f"toggle:{node.id}"
                
                self.canvas.create_oval(bx - r, by - r, bx + r, by + r,
                                        fill="#ffffff", outline="#666666",
                                        width=max(1, int(round(1.5 * z))),
                                        tags=(toggle_tag, "toggle", tag))
                self.canvas.create_text(bx, by, text=mark,
                                        font=("Arial", mark_font_size, "bold"),
                                        fill="#333333",
                                        tags=(toggle_tag, "toggle", tag))

        self.canvas.tag_bind("node", "<Button-1>", self.on_canvas_click)
        self.canvas.tag_bind("node", "<Double-Button-1>", self.on_canvas_double_click)
        self.canvas.tag_bind("toggle", "<Button-1>", self.on_canvas_click)

        bbox = self.canvas.bbox("all")
        if bbox:
            self.canvas.configure(scrollregion=(bbox[0] - 60, bbox[1] - 60, bbox[2] + 60, bbox[3] + 60))
        else:
            self.canvas.configure(scrollregion=(0, 0, 800, 600))

    def _delta_to_units(self, delta: int) -> int:
        if delta == 0: return 0
        raw = -delta
        units = raw // 40 if abs(raw) >= 120 else raw
        if units == 0: units = -1 if raw > 0 else 1
        return max(-4, min(4, int(units)))

    # FIX: 只在 macOS 上把 Command（0x8）当缩放修饰键；
    #      Windows/Linux 上 0x8 是 Alt、0x10 是 NumLock，用它们当缩放键会误触
    def _on_mousewheel(self, event):
        ctrl  = bool(event.state & 0x4)
        shift = bool(event.state & 0x1)
        cmd = (sys.platform == "darwin") and bool(event.state & 0x8)
        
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
        item_id = self.canvas.find_withtag("current")
        if not item_id: return
        
        tags = self.canvas.gettags(item_id[0])
        
        for tag in tags:
            if tag.startswith("toggle:"):
                node_id = tag.split(":", 1)[1]
                node = self.doc_root.find(node_id)
                if node:
                    node.collapsed = not node.collapsed
                    self.redraw()
                return
                
        for tag in tags:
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
        messagebox.showinfo("Copied", f"Node address copied: {addr}\n\nPaste in 'Jump' dialog to locate.")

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
            "Jump to Node",
            "Enter node address:\n(Supports node://<id>, ID, title, or 'parent/child' path)",
            parent=self.root)
        if not addr: return
        node = self.resolve_address(addr)
        if not node:
            messagebox.showinfo("Jump", f"Node not found: {addr}")
            return
        self._jump_to_node(node)

    def _jump_to_node(self, node):
        if not node: return
        self.expand_ancestors(node.id)
        self.select_node(node.id)
        self.center_node_in_view(node.id)
        self.notebook.select(self.tab_edit)

    def _build_node_context_menu(self):
        self.node_menu = tk.Menu(self.root, tearoff=0)
        self.node_menu.add_command(label="Copy Node Address", command=self._copy_node_address)
        self.node_menu.add_command(
            label="Jump to this Node",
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
        self.node_type_var.set(node.node_type)
        self.content_text.delete("1.0", tk.END)
        self.content_text.insert("1.0", node.content)
        self.redraw()

    def apply_node_edit(self):
        node = self.doc_root.find(self.selected_id)
        if not node: return
        node.title = self.title_var.get().strip() or "Unnamed Node"
        node.node_type = self.node_type_var.get()
        node.content = self.content_text.get("1.0", "end-1c")
        for card in self.cards:
            if card.node_id == node.id:
                card.front = node.title
                card.back = node.content.strip() or ("; ".join(c.title for c in node.children) or "(This node has no content)")
        self.redraw()
        self.refresh_card_tree()

    def add_child_node(self):
        parent = self.doc_root.find(self.selected_id)
        if not parent: return
        child = Node(title="New Child")
        parent.children.append(child)
        parent.collapsed = False
        self.selected_id = child.id
        self.select_node(child.id)

    def add_sibling_node(self):
        if self.selected_id == self.doc_root.id:
            messagebox.showinfo("Notice", "Root node cannot have siblings.")
            return
        parent = self.doc_root.find_parent(self.selected_id)
        if not parent: return
        new_node = Node(title="New Sibling")
        index = next((i for i, child in enumerate(parent.children) if child.id == self.selected_id), len(parent.children) - 1)
        parent.children.insert(index + 1, new_node)
        self.selected_id = new_node.id
        self.select_node(new_node.id)

    def delete_selected(self):
        if self.selected_id == self.doc_root.id:
            messagebox.showinfo("Notice", "Cannot delete root node.")
            return
        node = self.doc_root.find(self.selected_id)
        if not node: return
        if not messagebox.askyesno("Confirm", f"Delete node '{node.title}' and all its children?"):
            return
        descendant_ids = {n.id for n in node.walk_all()}
        self.doc_root.remove_node(self.selected_id)
        self.cards = [card for card in self.cards if card.node_id not in descendant_ids]
        self.selected_id = self.doc_root.id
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
        back = node.content.strip() or ("; ".join(child.title for child in node.children) or "(This node has no content)")
        card = Card(node_id=node.id, front=node.title, back=back)
        self.cards.append(card)
        self.refresh_card_tree()
        self.card_tree.selection_set(card.id)
        self.notebook.select(self.tab_cards)

    def refresh_card_tree(self):
        for item in self.card_tree.get_children():
            self.card_tree.delete(item)
        for card in sorted(self.cards, key=lambda c: (c.due, c.front)):
            due_display = "Completed" if card.is_completed else card.due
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
        node = self.doc_root.find(card.node_id) if card else None
        if node:
            self._jump_to_node(node)
        else:
            messagebox.showinfo("Notice", "Node not found.")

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
        card = Card(node_id="", front="New Card", back="")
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
        win.title("Edit Card")
        win.geometry("400x350")
        win.transient(self.root)
        win.grab_set()

        ttk.Label(win, text="Card Front (Question)").pack(anchor="w", padx=10, pady=(10, 0))
        front_var = tk.StringVar(value=card.front)
        ttk.Entry(win, textvariable=front_var).pack(fill=tk.X, padx=10, pady=4)

        ttk.Label(win, text="Card Back (Answer)").pack(anchor="w", padx=10, pady=(6, 0))
        back_text = tk.Text(win, height=10, wrap=tk.WORD)
        back_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)
        back_text.insert("1.0", card.back)

        def save_card():
            card.front = front_var.get().strip() or "Unnamed Card"
            card.back = back_text.get("1.0", "end-1c")
            self.refresh_card_tree()
            win.destroy()

        ttk.Button(win, text="Save", command=save_card).pack(pady=10)

    def start_review(self):
        today = date.today().isoformat()
        due_cards = [card for card in self.cards if card.due <= today and not card.is_completed]
        if not due_cards:
            messagebox.showinfo("Review", "No cards due for review today (or all completed).")
            return
        self.review_queue = sorted(due_cards, key=lambda c: c.due)
        self.current_card = None
        self.next_review_card()

    def next_review_card(self):
        if not self.review_queue:
            self.current_card = None
            self.review_front_var.set("Review session complete!")
            self._set_back_text("")
            self.review_status_var.set("")
            return
        self.current_card = self.review_queue.pop(0)
        self.review_front_var.set("Front: " + self.current_card.front)
        self._set_back_text("(Click 'Show Answer')")
        self.review_status_var.set(f"{len(self.review_queue)} cards remaining in queue, due date {self.current_card.due}")

    def _set_back_text(self, text):
        self.review_back_text.configure(state=tk.NORMAL)
        self.review_back_text.delete("1.0", tk.END)
        self.review_back_text.insert("1.0", text)
        self.review_back_text.configure(state=tk.DISABLED)

    def show_answer(self):
        if self.current_card:
            self._set_back_text(self.current_card.back)

    # FIX: 显式区分 None（取消）和空串；空串直接给提示，不进 int("")
    def review_next_time(self):
        if not self.current_card: return
            
        days_str = simpledialog.askstring(
            "Set Review Interval", 
            "Enter number of days for next review (e.g., 1 for tomorrow):",
            parent=self.root
        )
        if days_str is None: return
        days_str = days_str.strip()
        if not days_str:
            messagebox.showwarning("Error", "Please enter a valid positive integer.")
            return
            
        try:
            days = int(days_str)
            if days < 0: raise ValueError
        except ValueError:
            messagebox.showwarning("Error", "Please enter a valid positive integer.")
            return
            
        self.current_card.due = (date.today() + timedelta(days=days)).isoformat()
        self.current_card.repetitions += 1
        self.refresh_card_tree()
        self.next_review_card()

    def review_complete(self):
        if not self.current_card: return
        self.current_card.is_completed = True
        self.current_card.repetitions += 1
        self.refresh_card_tree()
        self.next_review_card()

    # FIX: 除了卡片，树里有节点或根节点有 content 时也提示，避免清空精心搭的思维导图
    def new_blank(self):
        has_tree = bool(self.doc_root.children) or bool(self.doc_root.content.strip())
        has_data = has_tree or bool(self.cards)
        if has_data and not messagebox.askyesno(
            "Confirm",
            "Creating a new blank project will clear the current mind map and cards. Continue?"):
            return
        self.doc_root = Node(title="New Mind Map")
        self.cards = []
        self.selected_id = self.doc_root.id
        self.refresh_card_tree()
        self.select_node(self.doc_root.id)

    # FIX: 加 try/except（磁盘满/只读目录/非法路径都会抛异常）；加 version 字段
    def save_project(self):
        path = filedialog.asksaveasfilename(
            title="Save Project", defaultextension=".json",
            filetypes=[("JSON", "*.json")])
        if not path: return
        data = {
            "version": 1,
            "root": self.doc_root.to_dict(),
            "cards": [card.to_dict() for card in self.cards],
        }
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            messagebox.showinfo("Save", "Project saved successfully.")
        except Exception as exc:
            messagebox.showerror("Save Failed", f"Error: {exc}")

    # FIX: 返回 bool；加载后重置复习状态，避免 Review 页残留旧项目的卡片
    def load_project_from_path(self, path) -> bool:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)

            if not isinstance(data, dict):
                raise ValueError("Invalid JSON: top-level must be an object.")

            root_data = data.get("root", {})
            cards_data = data.get("cards", [])

            if not isinstance(root_data, dict) or not root_data:
                raise ValueError("Invalid JSON format: 'root' node data not found.")
            if not isinstance(cards_data, list):
                cards_data = []

            self.doc_root = Node.from_dict(root_data)
            self.cards = [Card.from_dict(c) for c in cards_data if isinstance(c, dict)]

            self.selected_id = self.doc_root.id

            # 重置复习相关状态
            self.review_queue = []
            self.current_card = None
            self.review_front_var.set("Click 'Start Review'")
            self._set_back_text("")
            self.review_status_var.set("")

            self.refresh_card_tree()
            self.select_node(self.doc_root.id)
            return True
        except Exception as exc:
            messagebox.showerror("Open Failed", f"Error: {exc}")
            return False

    # FIX: 只在加载成功时弹 "Success"
    def open_project(self):
        path = filedialog.askopenfilename(
            title="Open Project", 
            filetypes=[("JSON", "*.json"), ("All Files", "*.*")]
        )
        if not path: return
        if self.load_project_from_path(path):
            messagebox.showinfo("Success", "Project opened successfully!")

# ================== Main Entry ==================
if __name__ == "__main__":
    root = tk.Tk()
    app = MindMapApp(root)
    
    if len(sys.argv) > 1:
        file_path = sys.argv[1]
        if os.path.exists(file_path):
            # 失败时 load_project_from_path 内部已弹错误框，无需重复提示
            app.load_project_from_path(file_path)
            
    root.mainloop()