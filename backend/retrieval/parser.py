# -*- coding: utf-8 -*-
"""文档解析：md 文本清洗 + 图题合并 + 按标题树结构化切分。

针对本语料的三个事实（实测）：
1. 201 篇 md，每篇都有完整的 #/## 标题树（162~281 个标题）
2. 1,877 处 ![](images/x.jpg) 引用，**全部无 alt 文字**
3. 1,121 处图题紧跟图片行；正文里有 954 条"表N"题注但 0 个 markdown 表格
   （表格全是截图，靠 VLM 管线补齐）

因此核心处理是：
- 清洗 PDF 抽取噪声（孤立 $$、DOI 行、纯符号行）
- 图片引用 + 紧随的图题合并成单一文本块（L1 零成本方案）
- 按标题层级切分，chunk 携带 论文名/章节路径/图片路径 的 metadata
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from core import config

# 短于此长度的纯文本碎片（页码、"·栏目名·"）不单独成 chunk
MIN_CHUNK_CHARS = 50

# 中文字符检测
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# --------------------------------------------------------------------------
# 清洗规则
# --------------------------------------------------------------------------

# 图片引用行：![](images/xxx/yyy.jpg)  可能有尾随空格
IMG_RE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)\s*\)")

# 图题：行首 "图1 xxx" / "图 1 xxx" / "图1-2 xxx"
FIG_CAPTION_RE = re.compile(r"^\s*图\s*\d+(?:\s*[-－.．]\s*\d+)?\s*\S")

# 表题：行首 "表1 xxx"
TAB_CAPTION_RE = re.compile(r"^\s*表\s*\d+(?:\s*[-－.．]\s*\d+)?\s*\S")

# 分图标注：(a) NH3-N / （b）COD
SUBLABEL_RE = re.compile(r"^[（(]\s*[a-zA-Z]\s*[)）]\s*\S{0,40}$")

# 标题行：# ~ ######
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")

# 纯噪声行：只有 $ / 符号 / 空
NOISE_RE = re.compile(r"^[\s$\\{}^_~`|*#\-+=<>\[\]().,;:'\"/\\]*$")

# DOI / 引用编号等低信息密度行
DOI_RE = re.compile(r"^\s*(?:DOI|doi)\s*[:：]")

# HTML 残留（部分语料是网页抓取，含 <table>/<tr>/<td> 与内联样式）
HTML_TAG_RE = re.compile(r"<[^>]{1,200}>")

# 网页导航样板行：这些是整个 chunk 都在讲导航时的典型内容
BOILERPLATE_HINTS = (
    "无障碍关怀版", "网站地图", "请输入您要搜索的内容", "政务公开", "工作动态",
    "法规政策标准", "网站首页", "上一页", "下一页", "版权所有", "ICP备",
    "简体", "繁体", "登录", "注册",
)


def _strip_html(line: str) -> str:
    """把 HTML 标签剥成可读文本，表格单元格用空格分隔。"""
    if "<" not in line or ">" not in line:
        return line
    # <td>/<th>/<tr> 边界换成制表符，保留表格结构感
    s = re.sub(r"</(?:td|th)>", "\t", line)
    s = re.sub(r"</(?:tr|table|p|div|h\d|li)>", "\n", s)
    s = s.replace("<br>", "\n").replace("<br/>", "\n")
    s = HTML_TAG_RE.sub("", s)
    # 解几个常见实体
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"')):
        s = s.replace(a, b)
    return s.strip()


def _is_boilerplate(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 60:
        return False
    return any(h in s for h in BOILERPLATE_HINTS)



def _clean_line(line: str) -> str:
    """单行清洗：去掉尾随空白、规范全角空格。"""
    line = line.replace("\u3000", " ").rstrip()
    return line


def _is_noise(line: str) -> bool:
    s = line.strip()
    if not s:
        return False  # 空行保留，作为段落边界
    if NOISE_RE.match(s):
        return True
    if DOI_RE.match(s):
        return True
    # 孤立的 $$ 或 \begin{...} 残留
    if s in ("$$", "\\$", "\\begin{cases}", "\\end{cases}"):
        return True
    return False


# --------------------------------------------------------------------------
# 结构模型
# --------------------------------------------------------------------------


@dataclass
class Block:
    """解析后的一个内容块。"""

    kind: str  # "text" | "heading" | "figure"
    text: str
    heading_path: list[str]
    images: list[str] = field(default_factory=list)
    figure_caption: str = ""
    table_caption: str = ""


@dataclass
class Chunk:
    """最终入库的 chunk。"""

    chunk_id: str
    doc_title: str
    heading_path: list[str]
    text: str
    images: list[str]
    chunk_type: str  # "text" | "figure"
    source_file: str

    def to_metadata(self) -> dict:
        return {
            "doc_title": self.doc_title,
            "heading_path": " > ".join(self.heading_path),
            "chunk_type": self.chunk_type,
            "source_file": self.source_file,
            # Chroma metadata 不支持 list，图片用分隔符拼成字符串
            "images": "|".join(self.images),
        }


_NAV_TITLE_RE = re.compile(
    r"(收藏|打印本页|关闭窗口|相关链接|返回顶部|版权所有|网站地图|"
    r"^摘要$|^ABSTRACT$|^目\s*录$|^参考文献$|^致\s*谢$|^附录)"
)
_TITLE_META_RE = re.compile(r"(姓名|指导教师|申请学位|专业[:：]|学号|单位[:：]|作者[:：])")


def _title_ok(text: str) -> bool:
    """判断一段文字适不适合当作论文标题。"""
    t = (text or "").strip()
    if not t or len(t) < 4:
        return False
    if _NAV_TITLE_RE.search(t):
        return False
    if _TITLE_META_RE.search(t):
        return False
    # 网页导航式碎片通常含大量标点或英文域名
    if re.search(r"http|www\.|【.*】", t):
        return False
    return True


def _norm_title_text(s: str) -> str:
    """比较标题用的归一化：忽略破折号、空白、全半角差异。"""
    t = unicodedata.normalize("NFKC", str(s or ""))
    t = t.translate(dict.fromkeys(map(ord, "—–−－‐‑‒―_～"), ord("-")))
    return re.sub(r"[\s\-·・「」【】\[\]（）()《》\"']", "", t).lower()


def _title_consistent(candidate: str, stem: str) -> bool:
    """候选标题与文件名是否指的是同一篇（允许全半角/破折号差异）。"""
    a, b = _norm_title_text(candidate), _norm_title_text(stem)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def _extract_title(path: Path, lines: list[str]) -> str:
    """论文标题。

    策略：**以文件名为准**。语料文件名就是论文标题，这是最可靠的来源；
    文档内部的 `#` 标题经常被污染——学位论文首个标题是"摘要"，
    网页保存的公告首个标题是"生态环境质量"甚至"【收藏】 【打印本页】 【关闭窗口】"，
    英文论文抓取不完整时会残留"上海水网资料下载占位页"。

    只有当文档内的一级标题与文件名**一致**（仅全半角/破折号差异）时，
    才采用文档内标题（保留原文里的规范写法），否则一律用文件名。
    """
    heads: list[tuple[int, str]] = []
    for line in lines:
        m = HEADING_RE.match(line)
        if m and m.group(2).strip():
            text = m.group(2).strip()
            if _is_boilerplate(text) or (BOILERPLATE_HINTS and BOILERPLATE_HINTS[0] in text):
                continue
            heads.append((len(m.group(1)), text))
        if len(heads) > 30:
            break

    stem = path.stem or path.name
    for level, text in heads:
        if level == 1 and _title_ok(text) and _title_consistent(text, stem):
            return text
    # 任意层级里与文件名一致的中文标题
    for level, text in heads:
        if _CJK_RE.search(text) and _title_ok(text) and _title_consistent(text, stem):
            return text
    return stem


def parse_markdown(path: Path, corpus_root: Path) -> tuple[str, list[Block]]:
    """把一个 md 文件解析成块序列。

    图片引用与它**紧随的**图题（图N ...）合并成一个 figure 块。
    实测 1,121 处图题紧跟图片，这是本语料的关键结构特征。
    """
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    # 先剥 HTML 标签（网页抓取的文档含 <table> 残留），再逐行清洗
    lines: list[str] = []
    for x in raw.splitlines():
        for sub in _strip_html(_clean_line(x)).splitlines():
            lines.append(_clean_line(sub))

    title = _extract_title(path, lines)
    blocks: list[Block] = []
    heading_path: list[str] = []

    # 待合并的图片上下文
    pending_images: list[str] = []
    pending_lines: list[str] = []

    def flush_pending() -> None:
        """把挂起的文本刷成一个 text 块。"""
        nonlocal pending_images, pending_lines
        if not pending_lines and not pending_images:
            return
        # 提取图题/表题
        fig_cap = next((l.strip() for l in pending_lines if FIG_CAPTION_RE.match(l)), "")
        tab_cap = next((l.strip() for l in pending_lines if TAB_CAPTION_RE.match(l)), "")
        text = "\n".join(x for x in pending_lines if x.strip()).strip()
        if text or pending_images:
            blocks.append(
                Block(
                    kind="text",
                    text=text,
                    heading_path=list(heading_path),
                    images=list(pending_images),
                    figure_caption=fig_cap,
                    table_caption=tab_cap,
                )
            )
        pending_images = []
        pending_lines = []

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]

        if _is_noise(line):
            # 噪声行本身丢弃，但保留空行作为段落边界
            if not line.strip():
                pending_lines.append("")
            i += 1
            continue

        # 网页导航样板行直接丢弃
        if _is_boilerplate(line):
            i += 1
            continue

        # 标题行
        m = HEADING_RE.match(line)
        if m:
            flush_pending()
            level = len(m.group(1))
            head = m.group(2).strip()
            # 英文 Abstract/Title 那类导航式标题不进路径，避免污染中文检索
            if _CJK_RE.search(head) or len(head) <= 20:
                heading_path = heading_path[: level - 1] + [head]
            blocks.append(Block(kind="heading", text=head, heading_path=list(heading_path)))
            i += 1
            continue

        # 图片引用行
        img_match = IMG_RE.search(line)
        if img_match and line.strip().startswith("!["):
            pending_images.append(img_match.group(1))
            # 吸收后续 1~3 行的图题/分图标注
            j = i + 1
            absorbed = 0
            while j < n and absorbed < 3:
                nxt = lines[j].strip()
                if not nxt:
                    j += 1
                    continue
                if FIG_CAPTION_RE.match(nxt) or SUBLABEL_RE.match(nxt):
                    pending_lines.append(nxt)
                    j += 1
                    absorbed += 1
                    continue
                break
            i = j
            continue

        pending_lines.append(line)
        i += 1

    flush_pending()
    return title, blocks


# --------------------------------------------------------------------------
# 切分
# --------------------------------------------------------------------------

# 段落分隔强度：中文句末 → 分号/逗号
SPLIT_MARKS = ["\n\n", "\n", "。", "！", "？", "；", "！", "，", " "]


def _dollar_positions(text: str) -> list[int]:
    """返回文本中所有「公式分隔符」$ 的位置。

    注意：
    - `$$` 块公式的两个 $ 也要算进去（它们成对出现，不影响奇偶）
    - 转义的 \\$ 不算
    """
    pos = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] == "$":
            i += 2
            continue
        if ch == "$":
            pos.append(i)
        i += 1
    return pos


# 公式内容判定：$...$ 之间应当「像 LaTeX」，而不是普通中文
_TEX_INNER_RE = re.compile(r"[\\^_{}=]|[\u0370-\u03ff]|[A-Za-z0-9]")
_CJK_RE_INNER = re.compile(r"[\u4e00-\u9fff]")


def _is_real_formula(inner: str) -> bool:
    """判断 $ 与 $ 之间的内容是否真的是公式。

    语料里存在 `为$( 2 . 4 2 ...$` 这种写法 —— 前一个 $ 其实不属于公式，
    真正公式从 `$(` 才开始。若把每个 $ 都当成分隔符，奇偶判断就会错位，
    导致切点落进公式内部却「看起来成对」。
    """
    s = inner
    if not s or len(s) > 800:
        return False
    if "\n" in s:
        return False
    # 必须含 LaTeX 特征
    if not _TEX_INNER_RE.search(s):
        return False
    # 中文占比过高 → 不是公式
    cjk = len(_CJK_RE_INNER.findall(s))
    if cjk and cjk > len(s) * 0.3:
        return False
    return True


def _formula_spans(text: str) -> list[tuple[int, int]]:
    """返回文本中所有「真实公式」的 (start, end) 区间（含 $ 本身）。

    只配对那些内容确实像 LaTeX 的 $...$，跳过误判的 $。
    另外识别 $$...$$ 块（作为一个整体区间）。
    """
    spans: list[tuple[int, int]] = []
    dollars = _dollar_positions(text)
    i = 0
    n = len(dollars)
    while i < n:
        s = dollars[i]
        # $$ 块
        if i + 1 < n and dollars[i + 1] == s + 1:
            # 找配对的 $$
            j = i + 2
            while j + 1 < n:
                if dollars[j + 1] == dollars[j] + 1:
                    spans.append((s, dollars[j + 1] + 1))
                    i = j + 2
                    break
                j += 1
            else:
                i = n
            continue
        # 单 $ ：逐个尝试「以 s 开头、与后面某个 $ 配对」是否构成真实公式。
        # 关键：s 与 s+1 之间的内容如果不像公式（例如 "$为$"），
        # 说明 s 不是公式起点，跳过它继续往后找。
        prev = s
        found = False
        for j in range(i + 1, n):
            if dollars[j] <= prev + 1:
                continue
            inner = text[prev + 1:dollars[j]]
            if _is_real_formula(inner):
                spans.append((prev, dollars[j] + 1))
                i = j + 1
                found = True
                break
            # prev 不是公式起点：把 prev 右移，继续尝试
            prev = dollars[j]
        if not found:
            i += 1
    return spans


def _inside_formula(text: str, pos: int) -> bool:
    """判断下标 pos 是否落在某个真实公式内部。"""
    if pos <= 0:
        return False
    for s, e in _formula_spans(text):
        if s < pos < e:
            return True
    return False


def _safe_cut(text: str, start: int, end: int) -> int:
    """把切点 end 调整到不打断 $...$ 公式的位置。

    若 end 落在公式内部，就前移到该公式的起始 $ 之前（宁短勿断）。
    """
    if not _inside_formula(text, end):
        return end
    # end 在公式内：向前找最近的未闭合 $
    dollars = _dollar_positions(text[:end])
    if not dollars:
        return end
    return max(start, dollars[-1])


def _safe_start(text: str, start: int) -> int:
    """把下一段起点 start 后移到不在公式内部。

    overlap 会让 start 回退到上一段尾部，而那里可能正是一个 $...$ 公式。
    注意：必须用「text[:start] 的 $ 奇偶」判断，不能只看局部区间——
    局部区间内 $ 恰好成对时会误判为安全。
    """
    if start <= 0 or start >= len(text):
        return start
    if not _inside_formula(text, start):
        return start
    # 在公式内：向后找到该公式的结束 $ 之后
    i = start
    while i < len(text):
        if text[i] == "$":
            return i + 1
        i += 1
    return len(text)


def _split_oversize(text: str, max_chars: int, overlap: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]

    pieces: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            # 从 max_chars 往回找最近的语义边界（优先中文句末标点）
            window = text[start:end]
            best = -1
            for mark in SPLIT_MARKS:
                pos = window.rfind(mark)
                if pos > best:
                    best = pos
            if best > max_chars * 0.5:
                end = start + best + 1
            # 关键：切点不能落在 $...$ 公式中间
            end = _safe_cut(text, start, end)
            # 极端情况：整段都是一个超长公式，强制按原长度切，避免死循环
            if end <= start:
                end = min(start + max_chars, len(text))
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= len(text):
            break
        nxt = max(end - overlap, start + 1)
        # overlap 回退点也不能落进公式内部
        nxt = _safe_start(text, nxt)
        if nxt <= start:
            nxt = end  # 防止死循环
        start = nxt
    return pieces


def build_chunks(
    title: str,
    blocks: list[Block],
    source_file: str,
    max_chars: int | None = None,
    overlap: int | None = None,
) -> Iterator[Chunk]:
    """把块序列切成 chunk。

    策略：
    - 在一个标题层级内累积文本，超过 max_chars 就切
    - 标题变化时强制结束当前 chunk（不跨章节混合）
    - 图片块单独成 figure chunk，文本里保留图题
    """
    max_chars = max_chars or config.CHUNK_MAX_CHARS
    overlap = overlap if overlap is not None else config.CHUNK_OVERLAP

    seq = 0
    buf: list[str] = []
    buf_path: list[str] = []
    buf_imgs: list[str] = []
    buf_figcap: list[str] = []
    # 过短章节的暂存：下一块生成时优先把它并进去，保证这类小节不被丢弃
    _pending_carry: list[tuple[list[str], str, list[str], list[str]]] = []

    def _drain_carry() -> None:
        """把暂存的短小节正文并入当前缓冲。"""
        nonlocal buf, buf_path, buf_imgs, buf_figcap, _pending_carry
        if not _pending_carry:
            return
        for cpath, ctext, cimgs, ccaps in _pending_carry:
            if not buf_path:
                buf_path = list(cpath)
            if ctext:
                buf.append(ctext)
            buf_imgs.extend(cimgs)
            buf_figcap.extend(ccaps)
        _pending_carry = []

    def _build() -> tuple[str, list[str], list[str], list[str]]:
        """把当前缓冲拼成 (full_text, heading_path, images, captions)。"""
        text = "\n".join(buf).strip()
        imgs = list(buf_imgs)
        caps = [c for c in buf_figcap if c]
        parts: list[str] = []
        if buf_path:
            parts.append("【" + " > ".join(buf_path) + "】")
        if text:
            parts.append(text)
        if caps:
            parts.append("\n[图片说明] " + "；".join(dict.fromkeys(caps)))
        if imgs and not parts:
            # 孤立图片：用占位文本保证它仍可被 VLM 描述召回
            parts.append("(图片)")
        return "\n".join(parts).strip(), list(buf_path), imgs, caps

    def emit(chunk_type: str = "text") -> Chunk | None:
        nonlocal seq, buf, buf_path, buf_imgs, buf_figcap
        raw_text = "\n".join(buf).strip()
        imgs = list(buf_imgs)

        # 空块：直接丢弃
        if not raw_text and not imgs:
            buf, buf_imgs, buf_figcap = [], [], []
            return None

        # 过短的纯文本小节：暂存，等下一块生成时并入。
        # 不能直接丢弃——"1.2 监测时间"这类只有一句话的方法学小节正文常不足 50 字，
        # 丢弃会让正确证据在索引中彻底消失（实测导致证据召回为 0）。
        if len(raw_text) < MIN_CHUNK_CHARS and not imgs:
            _pending_carry.append((list(buf_path), raw_text, imgs, list(buf_figcap)))
            buf, buf_imgs, buf_figcap = [], [], []
            return None

        # 先把暂存的短小节并入当前缓冲，再统一成块
        _drain_carry()
        full, path, imgs, caps = _build()

        seq += 1
        ch = Chunk(
            chunk_id=f"{source_file}#c{seq:04d}",
            doc_title=title,
            heading_path=list(path),
            text=full,
            images=imgs,
            chunk_type=chunk_type if imgs else "text",
            source_file=source_file,
        )
        buf, buf_imgs, buf_figcap = [], [], []
        return ch

    def flush_carry() -> Chunk | None:
        """文件末尾仍有暂存小节时，单独落成一块，避免丢失。"""
        nonlocal seq
        if not _pending_carry:
            return None
        texts = []
        path: list[str] = []
        for cpath, ctext, _ci, _cc in _pending_carry:
            if not path:
                path = list(cpath)
            if ctext:
                texts.append(ctext)
        _pending_carry.clear()
        body = "\n".join(texts).strip()
        if not body:
            return None
        parts = []
        if path:
            parts.append("【" + " > ".join(path) + "】")
        parts.append(body)
        seq += 1
        return Chunk(
            chunk_id=f"{source_file}#c{seq:04d}",
            doc_title=title,
            heading_path=list(path),
            text="\n".join(parts).strip(),
            images=[],
            chunk_type="text",
            source_file=source_file,
        )

    for b in blocks:
        if b.kind == "heading":
            # 标题变化：先把已有缓冲落盘
            existing = emit()
            if existing:
                yield existing
            buf_path = list(b.heading_path)
            continue

        # 章节变化检测（块路径与缓冲路径不同 → 换章）
        if buf_path and b.heading_path != buf_path:
            existing = emit()
            if existing:
                yield existing
            buf_path = list(b.heading_path)

        # 上一轮被暂存的短小节，优先并入当前块
        _drain_carry()

        # 预算要扣掉 "【章节路径】" 前缀，否则最终 chunk 会超上限
        prefix_len = len(" > ".join(buf_path)) + 3 if buf_path else 0
        budget = max_chars - prefix_len
        cur_len = sum(len(x) for x in buf)

        # 图片块：文本 + 图题 + 图片路径
        if b.images:
            cap_text = b.figure_caption or b.table_caption
            piece = b.text.strip()
            # 图题会追加到块尾，先预留它占的长度再判断装不装得下
            cap_cost = (len(cap_text) + 1) if cap_text else 0
            if cur_len + len(piece) + cap_cost > budget and buf:
                existing = emit()
                if existing:
                    yield existing
            # 图片块的正文本身可能超预算（大段描述+图），需要先切
            if piece and len(piece) > budget:
                parts = _split_oversize(piece, budget, overlap)
                # 最后一段留在缓冲里接图题，其余先落盘
                for part in parts[:-1]:
                    buf.append(part)
                    existing = emit()
                    if existing:
                        yield existing
                buf.append(parts[-1])
            elif piece:
                buf.append(piece)
            if cap_text:
                buf_figcap.append(cap_text)
            buf_imgs.extend(b.images)
            continue

        # 文本块：先用缓冲装下，装不下就 emit 再装
        if cur_len + len(b.text) > budget and buf:
            existing = emit()
            if existing:
                yield existing

        # 单块本身就超预算 → 按语义边界硬切
        if len(b.text) > budget:
            for part in _split_oversize(b.text, budget, overlap):
                buf.append(part)
                existing = emit()
                if existing:
                    yield existing
            buf = []
        else:
            buf.append(b.text)
            if b.figure_caption:
                buf_figcap.append(b.figure_caption)

    tail = emit()
    if tail:
        yield tail
    leftover = flush_carry()
    if leftover:
        yield leftover
