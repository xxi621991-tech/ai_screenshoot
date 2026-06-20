"""
截图工具 — 带 GUI 的一键截图脚本。
依赖：pip install pillow
"""

import base64
import io
import json
import os
import socket
import time
import tkinter as tk
import urllib.request
import urllib.error
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from PIL import ImageGrab

# ── 路径与常量 ─────────────────────────────────────────────

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# GUI 设置文件
CONFIG_PATH = os.path.join(BASE_DIR, "screenshot_config.json")
# 大模型 API 配置文件（LLM 配置的唯一权威来源）
LLM_CONFIG_PATH = os.path.join(BASE_DIR, "llm_config.json")
# 单实例检测端口
LOCK_PORT = 19999
# API 请求超时（秒）
LLM_TIMEOUT = 30

# 支持的图片格式
FORMATS = ("PNG", "JPG", "BMP", "GIF")


class ScreenshotApp:
    """截图应用，提供 tkinter 窗口与截图核心逻辑。"""

    def __init__(self):
        # 单实例检测 — 已在运行则弹窗提示并退出
        if not self._check_single_instance():
            messagebox.showinfo("提示", "截图工具已在运行中")
            raise SystemExit(0)

        self.root = tk.Tk()
        self.root.title("截图工具")
        self.root.resizable(False, False)

        # 从 GUI 配置文件加载设置
        config = self._load_config()
        # 保存（默认 scripts/screenshots）
        self.save_dir = config.get("save_dir", os.path.join(BASE_DIR, "screenshots"))
        self.format_var = tk.StringVar(value=config.get("format", "PNG"))
        # 保存截图文件开关（关闭时 LLM 识别后自动删除）
        self.save_image = config.get("save_image", True)
        self.save_image_var = tk.BooleanVar(value=self.save_image)
        # LLM 输出目录（默认 scripts/llm_outputs）
        self.llm_output_dir = config.get("llm_output_dir", os.path.join(BASE_DIR, "llm_outputs"))
        # 通用
        self.window_width = config.get("window_width", 240)
        self.window_height = config.get("window_height", 180)
        self.topmost = config.get("topmost", False)
        self.root.attributes("-topmost", self.topmost)
        # 大模型（开关类存于 GUI 配置）
        self.enable_llm = config.get("enable_llm", False)
        self.enable_llm_var = tk.BooleanVar(value=self.enable_llm)
        self.use_visual_llm_config = config.get("use_visual_llm_config", False)
        # LLM API 字段统一从 llm_config.json 加载（唯一权威来源）
        llm = self._load_llm_config()
        self.base_url = llm.get("base_url", "https://api.openai.com/v1") if llm else ""
        self.api_key = llm.get("api_key", "") if llm else ""
        self.model = llm.get("model", "gpt-4o") if llm else ""
        self.system_prompt = llm.get(
            "system_prompt", "请详细识别并描述这张截图中的所有文字内容。",
        ) if llm else ""

        # 控件引用
        self._status_label: tk.Label | None = None
        self._save_dir_label: tk.Label | None = None

        self._setup_ui()
        self._center_window()

    # ── GUI 构建 ────────────────────────────────────────────

    def _setup_ui(self) -> None:
        """构建界面布局：标题、设置按钮、截图按钮、状态栏。"""
        frame = tk.Frame(self.root, padx=15, pady=10)
        frame.pack(expand=True, fill="both")

        # 标题
        tk.Label(
            frame,
            text="截图工具",
            font=("Microsoft YaHei", 13, "bold"),
        ).pack(pady=(0, 6))

        # 设置按钮
        tk.Button(
            frame,
            text="设置",
            font=("Microsoft YaHei", 10),
            width=12,
            height=1,
            command=self._open_settings,
        ).pack(pady=(0, 4))

        # 截图按钮
        tk.Button(
            frame,
            text="截取屏幕",
            font=("Microsoft YaHei", 10),
            width=12,
            height=1,
            command=self._take_screenshot,
        ).pack(pady=(0, 4))

        # 状态标签
        self._status_label = tk.Label(
            frame,
            text="准备就绪，点击按钮开始截图",
            font=("Microsoft YaHei", 8),
            fg="gray",
        )
        self._status_label.pack(pady=(2, 0))

        # 保存目录提示（独立引用，便于动态更新）
        self._save_dir_label = tk.Label(
            frame,
            text=f"保存目录：{self.save_dir}",
            font=("Microsoft YaHei", 8),
            fg="darkgray",
        )
        self._save_dir_label.pack(pady=(6, 0))

    def _center_window(self) -> None:
        """将窗口居中于屏幕，尺寸由用户设置决定。"""
        self.root.update_idletasks()
        w, h = self.window_width, self.window_height
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = (sw - w) // 2
        y = (sh - h) // 2
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    # ── 截图核心逻辑 ────────────────────────────────────────

    def _take_screenshot(self) -> None:
        """隐藏窗口 → 截取全屏 → 保存图片 → 恢复窗口。

        异常会在 finally 中保证窗口恢复，并通过状态栏反馈给用户。
        """
        try:
            # 隐藏窗口，避免截到自身
            self.root.withdraw()
            # 等待窗口彻底消失（部分系统需要短暂延迟）
            time.sleep(0.2)

            # 校验保存目录
            if not self.save_dir:
                self._update_status("保存目录未设置，请在设置中配置", "red")
                return

            # 生成保存路径（时间戳 + 用户选择的格式）
            ext = self.format_var.get().lower()
            filename = datetime.now().strftime(f"screenshot_%Y%m%d_%H%M%S.{ext}")
            filepath = os.path.join(self.save_dir, filename)

            # 截取全屏
            img = ImageGrab.grab()

            # 保存到文件
            img.save(filepath)

        except ImageGrab.UnavailableError:
            self._update_status("截图功能不可用（可能无显示器或权限不足）", "red")
        except FileNotFoundError:
            self._update_status(f"保存目录不存在：{self.save_dir}", "red")
        except PermissionError:
            self._update_status("无写入权限，请更换保存目录", "red")
        except Exception as e:
            self._update_status(f"截图失败：{e}", "red")
        else:
            status_text = f"截图已保存：{filename}"
            # 若启用大模型识图，则进行识别
            if self.enable_llm:
                llm_result = self._recognize_image(img)
                if llm_result:
                    status_text += " + 识别结果已保存"
            # 若不保留截图，识别完成后删除
            if not self.save_image:
                try:
                    os.remove(filepath)
                except OSError:
                    pass
                status_text = status_text.replace(f"截图已保存：{filename}", "截图已识别（不保存）")
            self._update_status(status_text, "green")
        finally:
            # 无论成败，确保窗口恢复
            self.root.deiconify()

    # ── 设置弹窗 ────────────────────────────────────────────

    def _open_settings(self) -> None:
        """打开设置弹窗，使用 Notebook 分三个标签页管理所有设置。"""
        dialog = tk.Toplevel(self.root)
        dialog.title("设置")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()

        notebook = ttk.Notebook(dialog)
        notebook.pack(fill="both", expand=True, padx=8, pady=(8, 0))

        # ──────────── 通用标签页 ────────────
        tab_general = ttk.Frame(notebook, padding=12)
        notebook.add(tab_general, text="通用")

        ttk.Label(tab_general, text="窗口尺寸", font=("Microsoft YaHei", 10, "bold")).pack(
            anchor="w", pady=(0, 8)
        )
        size_frame = ttk.Frame(tab_general)
        size_frame.pack(anchor="w")
        width_var = tk.IntVar(value=self.window_width)
        height_var = tk.IntVar(value=self.window_height)
        ttk.Label(size_frame, text="宽", font=("Microsoft YaHei", 9)).pack(side="left")
        tk.Spinbox(
            size_frame, textvariable=width_var, from_=200, to=800,
            width=5, font=("Microsoft YaHei", 9),
        ).pack(side="left", padx=(2, 10))
        ttk.Label(size_frame, text="高", font=("Microsoft YaHei", 9)).pack(side="left")
        tk.Spinbox(
            size_frame, textvariable=height_var, from_=150, to=600,
            width=5, font=("Microsoft YaHei", 9),
        ).pack(side="left", padx=(2, 0))

        topmost_var = tk.BooleanVar(value=self.topmost)
        ttk.Checkbutton(
            tab_general, text="窗口始终置顶", variable=topmost_var,
        ).pack(anchor="w", pady=(10, 0))

        # ──────────── 大模型标签页 ────────────
        tab_llm = ttk.Frame(notebook, padding=12)
        notebook.add(tab_llm, text="大模型")

        llm_var = tk.BooleanVar(value=self.enable_llm)
        ttk.Checkbutton(
            tab_llm, text="启用大模型识图", variable=llm_var,
        ).pack(anchor="w", pady=(0, 8))

        # 可视化 API 设置开关
        vis_var = tk.BooleanVar(value=self.use_visual_llm_config)

        # ── 文件路径提示（可视化关闭时显示）──
        file_frame = ttk.Frame(tab_llm)
        ttk.Label(file_frame, text="API 配置文件路径：", font=("Microsoft YaHei", 9)).pack(
            anchor="w"
        )
        ttk.Label(
            file_frame, text=LLM_CONFIG_PATH, font=("Microsoft YaHei", 8),
            foreground="gray",
        ).pack(anchor="w", pady=(0, 2))
        ttk.Label(
            file_frame, text="（请用文本编辑器修改此文件）",
            font=("Microsoft YaHei", 8), foreground="gray",
        ).pack(anchor="w")

        # ── 可视化表单（可视化启用时显示）──
        vis_frame = ttk.Frame(tab_llm)

        ttk.Label(vis_frame, text="接口地址", font=("Microsoft YaHei", 9)).pack(
            anchor="w", pady=(0, 2)
        )
        base_url_var = tk.StringVar()
        ttk.Entry(vis_frame, textvariable=base_url_var, width=42).pack(
            anchor="w", pady=(0, 8)
        )

        ttk.Label(vis_frame, text="API Key", font=("Microsoft YaHei", 9)).pack(
            anchor="w", pady=(0, 2)
        )
        api_key_var = tk.StringVar()
        ttk.Entry(vis_frame, textvariable=api_key_var, width=42, show="*").pack(
            anchor="w", pady=(0, 8)
        )

        ttk.Label(vis_frame, text="模型名称", font=("Microsoft YaHei", 9)).pack(
            anchor="w", pady=(0, 2)
        )
        model_var = tk.StringVar()
        ttk.Entry(vis_frame, textvariable=model_var, width=42).pack(
            anchor="w", pady=(0, 8)
        )

        ttk.Label(vis_frame, text="提示词", font=("Microsoft YaHei", 9)).pack(
            anchor="w", pady=(0, 2)
        )
        prompt_text = tk.Text(vis_frame, width=42, height=4, font=("Microsoft YaHei", 9))
        prompt_text.pack(anchor="w")

        # 从 llm_config.json 实时读取填入表单
        def _refresh_vis_form() -> None:
            """从 llm_config.json 读取最新值，刷新可视化表单。"""
            llm = self._load_llm_config()
            if llm is None:
                llm = {}
            base_url_var.set(llm.get("base_url", ""))
            api_key_var.set(llm.get("api_key", ""))
            model_var.set(llm.get("model", ""))
            prompt_text.delete("1.0", "end")
            prompt_text.insert("1.0", llm.get("system_prompt", ""))

        def _toggle_vis() -> None:
            """切换可视化表单与文件路径提示的显隐。"""
            if vis_var.get():
                _refresh_vis_form()          # 切换为 ON 时从文件加载最新值
                file_frame.pack_forget()
                vis_frame.pack(anchor="w", fill="x")
            else:
                vis_frame.pack_forget()
                file_frame.pack(anchor="w", fill="x")

        ttk.Checkbutton(
            tab_llm, text="启用可视化 API 设置", variable=vis_var,
            command=_toggle_vis,
        ).pack(anchor="w", pady=(0, 8))

        # 初始显隐状态
        if self.use_visual_llm_config:
            _refresh_vis_form()
            file_frame.pack_forget()
            vis_frame.pack(anchor="w", fill="x")
        else:
            vis_frame.pack_forget()
            file_frame.pack(anchor="w", fill="x")

        # ──────────── 保存标签页 ────────────
        tab_save = ttk.Frame(notebook, padding=12)
        notebook.add(tab_save, text="保存")

        ttk.Label(tab_save, text="保存目录", font=("Microsoft YaHei", 10, "bold")).pack(
            anchor="w", pady=(0, 4)
        )
        dir_frame = ttk.Frame(tab_save)
        dir_frame.pack(anchor="w", fill="x", pady=(0, 10))
        dir_var = tk.StringVar(value=self.save_dir)
        ttk.Entry(dir_frame, textvariable=dir_var, width=34).pack(side="left")

        def _pick_directory() -> None:
            directory = filedialog.askdirectory(
                title="选择截图保存目录",
                initialdir=dir_var.get() or self.save_dir,
            )
            if directory:
                dir_var.set(directory)

        ttk.Button(dir_frame, text="选择", command=_pick_directory, width=6).pack(
            side="left", padx=(4, 0)
        )

        ttk.Label(tab_save, text="保存格式", font=("Microsoft YaHei", 10, "bold")).pack(
            anchor="w", pady=(0, 4)
        )
        fmt_var = tk.StringVar(value=self.format_var.get())
        tk.OptionMenu(tab_save, fmt_var, *FORMATS).pack(anchor="w", pady=(0, 10))

        # 保存截图文件开关
        save_image_var = tk.BooleanVar(value=self.save_image)
        ttk.Checkbutton(
            tab_save, text="保存截图文件", variable=save_image_var,
        ).pack(anchor="w", pady=(0, 4))

        # LLM 输出目录（独立路径）
        ttk.Label(tab_save, text="LLM 输出目录", font=("Microsoft YaHei", 10, "bold")).pack(
            anchor="w", pady=(0, 4)
        )
        llm_dir_frame = ttk.Frame(tab_save)
        llm_dir_frame.pack(anchor="w", fill="x")
        llm_output_dir_var = tk.StringVar(value=self.llm_output_dir)
        ttk.Entry(llm_dir_frame, textvariable=llm_output_dir_var, width=34).pack(side="left")

        def _pick_llm_output_dir() -> None:
            directory = filedialog.askdirectory(
                title="选择 LLM 识别结果存放目录",
                initialdir=llm_output_dir_var.get() or BASE_DIR,
            )
            if directory:
                llm_output_dir_var.set(directory)

        ttk.Button(llm_dir_frame, text="选择", command=_pick_llm_output_dir, width=6).pack(
            side="left", padx=(4, 0)
        )

        # ──────────── 底部按钮 ────────────
        btn_frame = ttk.Frame(dialog)
        btn_frame.pack(pady=(6, 8))

        def _apply() -> None:
            """应用全部设置 → 持久化 → 同步文件 → 刷新主窗口 → 关闭弹窗。"""
            # 路径校验
            new_save_dir = dir_var.get().strip()
            new_llm_dir = llm_output_dir_var.get().strip()
            if not new_save_dir:
                messagebox.showwarning("提示", "保存目录不能为空", parent=dialog)
                return
            if not new_llm_dir:
                messagebox.showwarning("提示", "LLM 输出目录不能为空", parent=dialog)
                return
            # 通用
            self.window_width = width_var.get()
            self.window_height = height_var.get()
            self.topmost = topmost_var.get()
            self.root.attributes("-topmost", self.topmost)
            # 大模型
            self.enable_llm = llm_var.get()
            self.enable_llm_var.set(self.enable_llm)
            self.use_visual_llm_config = vis_var.get()
            # 只有可视化开启时才将表单值更新到实例属性并写回文件
            if self.use_visual_llm_config:
                new_base_url = base_url_var.get().strip()
                if not new_base_url:
                    messagebox.showwarning("提示", "接口地址不能为空", parent=dialog)
                    return
                self.base_url = new_base_url
                self.api_key = api_key_var.get()
                self.model = model_var.get()
                self.system_prompt = prompt_text.get("1.0", "end-1c")
                self._save_llm_config()
            # 保存
            self.save_dir = new_save_dir
            self.format_var.set(fmt_var.get())
            self.save_image = save_image_var.get()
            self.save_image_var.set(self.save_image)
            self.llm_output_dir = new_llm_dir
            self._save_config()
            self._center_window()
            if self._save_dir_label is not None:
                self._save_dir_label.config(text=f"保存目录：{self.save_dir}")
            dialog.destroy()

        ttk.Button(btn_frame, text="保存", command=_apply, width=8).pack(
            side="left", padx=4
        )
        ttk.Button(btn_frame, text="取消", command=dialog.destroy, width=8).pack(
            side="left", padx=4
        )

        # 弹窗居中
        dialog.update_idletasks()
        dw, dh = dialog.winfo_width(), dialog.winfo_height()
        sw = dialog.winfo_screenwidth()
        sh = dialog.winfo_screenheight()
        dialog.geometry(f"+{(sw - dw) // 2}+{(sh - dh) // 2}")

    # ── 配置持久化 ──────────────────────────────────────────

    def _load_config(self) -> dict:
        """从 JSON 配置文件读取设置，文件不存在则返回空字典。"""
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save_config(self) -> None:
        """将 GUI 设置写入 screenshot_config.json（API 凭据除外）。"""
        config = {
            "save_dir": self.save_dir,
            "format": self.format_var.get(),
            "save_image": self.save_image,
            "llm_output_dir": self.llm_output_dir,
            "window_width": self.window_width,
            "window_height": self.window_height,
            "topmost": self.topmost,
            "enable_llm": self.enable_llm,
            "use_visual_llm_config": self.use_visual_llm_config,
        }
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)

    # ── 大模型识图 ──────────────────────────────────────────

    def _load_llm_config(self) -> dict | None:
        """从 llm_config.json 读取 API 配置。

        Returns:
            配置字典，文件不存在或格式有误时返回空字典以使用默认值。
        """
        try:
            with open(LLM_CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def _save_llm_config(self) -> None:
        """将当前 LLM 配置写回 llm_config.json（可视化编辑时调用）。"""
        config = {
            "base_url": self.base_url,
            "api_key": self.api_key,
            "model": self.model,
            "system_prompt": self.system_prompt,
        }
        with open(LLM_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)

    @staticmethod
    def _parse_stream_response(raw: str) -> str:
        """解析百炼 SSE 流式响应，拼接 delta 文本。

        SSE 格式示例：data: {"choices":[{"delta":{"content":"你好"}}]}

        Args:
            raw: 流式响应的原始文本。

        Returns:
            拼接后的完整回复文本。
        """
        parts = []
        for line in raw.splitlines():
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                continue
            try:
                chunk = json.loads(data_str)
                delta = chunk.get("choices", [{}])[0].get("delta", {})
                text = delta.get("content", "")
                if text:
                    parts.append(text)
            except (json.JSONDecodeError, KeyError, IndexError):
                continue
        return "".join(parts)

    @staticmethod
    def _make_filename_prefix(prompt: str) -> str:
        """从提示词截取前 10 个字符作为文件名前缀，去除非法字符。"""
        prefix = prompt.strip().replace("\n", " ")[:10]
        for ch in r'\/:*?"<>|':
            prefix = prefix.replace(ch, "")
        return prefix.strip() or "llm_result"

    def _recognize_image(self, img) -> bool:
        """调用大模型 API 识别截图内容，保存并自动打开结果。

        API 配置始终从 llm_config.json 读取（唯一权威来源）。
        结果保存至用户指定的 llm_output_dir，文件以「提示词前缀+时间戳」命名。

        Args:
            img: PIL Image 对象。

        Returns:
            True  — 识别成功，结果已保存并弹出。
            False — 识别失败。
        """
        # 统一从 llm_config.json 读取
        llm_config = self._load_llm_config()
        if llm_config is None:
            self._update_status("未找到 llm_config.json，请在设置中配置", "red")
            return False

        base_url = llm_config.get("base_url", "").rstrip("/")
        api_key = llm_config.get("api_key", "")
        model = llm_config.get("model", "gpt-4o")
        system_prompt = llm_config.get(
            "system_prompt", "请详细识别并描述这张截图中的所有文字内容。",
        )

        if not base_url or not api_key:
            self._update_status("接口地址或 API Key 未配置", "red")
            return False

        # 将图片转为 base64
        buffer = io.BytesIO()
        img.save(buffer, format="PNG")
        b64_data = base64.b64encode(buffer.getvalue()).decode("utf-8")

        url = f"{base_url}/chat/completions"

        # 百炼（DashScope）qwen-omni 系列需要流式格式
        if "dashscope" in base_url:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": [
                        {"type": "text", "text": system_prompt},
                    ]},
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {
                                "url": f"data:image/png;base64,{b64_data}",
                            }},
                            {"type": "text", "text": "请识别这张图片的内容"},
                        ],
                    },
                ],
                "modalities": ["text"],
                "stream": True,
                "stream_options": {"include_usage": True},
            }
        else:
            # 标准 OpenAI 兼容格式
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/png;base64,{b64_data}",
                                },
                            },
                            {"type": "text", "text": system_prompt},
                        ],
                    },
                ],
            }

        try:
            req = urllib.request.Request(
                url=url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
            )
            with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
                raw = resp.read().decode("utf-8")

            # 解析响应：百炼流式数据为 SSE 格式，需要逐行拼接
            if "dashscope" in base_url:
                content = self._parse_stream_response(raw)
            else:
                data = json.loads(raw)
                content = data["choices"][0]["message"]["content"]

        except urllib.error.HTTPError as e:
            self._update_status(f"API 请求失败：HTTP {e.code}", "red")
            return False
        except urllib.error.URLError as e:
            self._update_status(f"网络错误：{e.reason}", "red")
            return False
        except Exception as e:
            self._update_status(f"大模型识图失败：{e}", "red")
            return False

        # 校验输出目录
        if not self.llm_output_dir:
            self._update_status("LLM 输出目录未设置，请在设置中配置", "red")
            return False

        # 保存到用户指定的输出目录（提示词前缀 + 时间戳命名）
        prefix = self._make_filename_prefix(system_prompt)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        txt_name = f"{prefix}_{timestamp}.txt"
        txt_path = os.path.join(self.llm_output_dir, txt_name)
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(content)

        # 自动用系统默认程序打开 txt 文件
        os.startfile(txt_path)

        return True

    # ── 单实例检测 ──────────────────────────────────────────

    def _check_single_instance(self) -> bool:
        """尝试绑定本地端口来检测是否已有实例在运行。

        Returns:
            True  — 端口绑定成功，可以启动。
            False — 端口已被占用，已有实例在运行。
        """
        try:
            self._lock_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._lock_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._lock_socket.bind(("127.0.0.1", LOCK_PORT))
            return True
        except OSError:
            return False

    # ── 状态更新 ────────────────────────────────────────────

    def _update_status(self, text: str, color: str) -> None:
        """更新状态栏文字与颜色。"""
        if self._status_label is not None:
            self._status_label.config(text=text, fg=color)

    # ── 入口 ────────────────────────────────────────────────

    def run(self) -> None:
        """启动 tkinter 主循环。"""
        self.root.mainloop()


if __name__ == "__main__":
    app = ScreenshotApp()
    app.run()
