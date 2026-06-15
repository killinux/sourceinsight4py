#!/usr/bin/env python3
"""
callgraph.py — 把指定文件或目录里的 Python 代码调用关系展示出来。

零第三方依赖，只用标准库的 ast 做静态分析。

用法示例:
    # 分析整个目录，生成交互式 HTML 并自动用浏览器打开
    python3 callgraph.py ./myproject -o graph.html --open

    # 只看某个函数相关的调用子图（上下游都展开）
    python3 callgraph.py ./myproject --focus MyClass.run

    # 输出 Graphviz DOT（之后可 dot -Tsvg）
    python3 callgraph.py app.py -f dot -o graph.dot

    # 在终端打印调用树
    python3 callgraph.py app.py -f tree --focus main

输出格式 (-f/--format):
    html  交互式网页（默认，可拖拽/搜索/点击高亮上下游），无需 graphviz
    dot   Graphviz DOT 文本
    tree  终端文本树
    json  原始调用关系数据
"""

import argparse
import ast
import json
import os
import sys
import webbrowser
from collections import defaultdict


class Definition:
    """一个被定义的函数 / 方法。"""

    def __init__(self, qualname, simplename, module, cls, lineno, file):
        self.qualname = qualname        # 全局唯一: module.Class.method
        self.simplename = simplename    # 函数本名
        self.module = module            # 所属模块（按文件路径推导）
        self.cls = cls                  # 所属类名，没有则 None
        self.lineno = lineno
        self.file = file


class ModuleAnalyzer(ast.NodeVisitor):
    """遍历单个模块的 AST，收集定义、调用、import 别名。"""

    def __init__(self, module, file):
        self.module = module
        self.file = file
        self.defs = []                  # list[Definition]
        # callsites: 调用方 qualname -> set(被调用的 simple name 候选键)
        self.callsites = defaultdict(set)
        self.imports = {}               # 本模块内的 import 别名 -> 目标名
        self._scope = []                # 当前所在的 (kind, name) 栈

    # ---- import 收集 ----
    def visit_Import(self, node):
        for a in node.names:
            self.imports[a.asname or a.name.split(".")[0]] = a.name
        self.generic_visit(node)

    def visit_ImportFrom(self, node):
        for a in node.names:
            self.imports[a.asname or a.name] = a.name
        self.generic_visit(node)

    # ---- 定义收集 ----
    def visit_ClassDef(self, node):
        self._scope.append(("class", node.name))
        self.generic_visit(node)
        self._scope.pop()

    def visit_FunctionDef(self, node):
        self._handle_func(node)

    def visit_AsyncFunctionDef(self, node):
        self._handle_func(node)

    def _current_class(self):
        for kind, name in reversed(self._scope):
            if kind == "class":
                return name
        return None

    def _qualname(self, name):
        parts = [self.module] + [n for _, n in self._scope] + [name]
        return ".".join(parts)

    def _handle_func(self, node):
        cls = self._current_class()
        qual = self._qualname(node.name)
        self.defs.append(
            Definition(qual, node.name, self.module, cls, node.lineno, self.file)
        )
        # 在函数体作用域内收集调用
        self._scope.append(("func", node.name))
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                key = self._callee_key(child.func)
                if key:
                    self.callsites[qual].add(key)
        self._scope.pop()

    def _callee_key(self, func):
        """从 Call.func 提取一个用于后续解析的候选名。"""
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            # foo.bar() / self.bar() / module.func() -> 用最后一段方法名
            return func.attr
        return None


def py_files(path):
    if os.path.isfile(path):
        yield path
        return
    skip = {".git", ".venv", "venv", "__pycache__", "node_modules",
            ".tox", "build", "dist", ".mypy_cache"}
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in skip]
        for fn in files:
            if fn.endswith(".py"):
                yield os.path.join(root, fn)


def module_name(file, base):
    """根据文件路径推导一个简短的模块名。"""
    rel = os.path.relpath(file, base)
    rel = rel[:-3] if rel.endswith(".py") else rel
    parts = [p for p in rel.split(os.sep) if p and p != "."]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else "__main__"


def build_graph(target):
    base = target if os.path.isdir(target) else os.path.dirname(target) or "."
    all_defs = []          # list[Definition]
    callsites = {}         # caller qualname -> set(候选名)
    parse_errors = []

    for f in py_files(target):
        try:
            src = open(f, encoding="utf-8").read()
            tree = ast.parse(src, filename=f)
        except (SyntaxError, UnicodeDecodeError) as e:
            parse_errors.append((f, str(e)))
            continue
        mod = module_name(f, base)
        a = ModuleAnalyzer(mod, f)
        a.visit(tree)
        all_defs.extend(a.defs)
        callsites.update(a.callsites)

    # 建立 simple name -> [qualnames] 的索引，用于解析调用
    by_simple = defaultdict(list)
    for d in all_defs:
        by_simple[d.simplename].append(d.qualname)
    qual_set = {d.qualname for d in all_defs}

    # 解析调用：把候选名映射到项目内已知的定义
    edges = set()          # (caller_qual, callee_qual)
    for caller, keys in callsites.items():
        caller_mod = caller.split(".")[0]
        caller_cls = None
        # 推导 caller 的类（用于优先匹配同类方法）
        for d in all_defs:
            if d.qualname == caller:
                caller_cls = d.cls
                break
        for key in keys:
            candidates = by_simple.get(key, [])
            if not candidates:
                continue  # 外部库/内建函数，跳过
            chosen = _pick(candidates, caller_mod, caller_cls, all_defs)
            for c in chosen:
                if c != caller:        # 忽略直接自递归造成的自环噪音（可改）
                    edges.add((caller, c))

    return {
        "defs": all_defs,
        "edges": sorted(edges),
        "qual_set": qual_set,
        "errors": parse_errors,
    }


def _pick(candidates, caller_mod, caller_cls, all_defs):
    """在同名候选里挑最可能的目标。唯一就直接用；否则按 类>模块 的就近原则。"""
    if len(candidates) == 1:
        return candidates
    info = {d.qualname: d for d in all_defs}
    # 1) 同类方法优先
    if caller_cls:
        same = [c for c in candidates
                if info[c].cls == caller_cls and info[c].module == caller_mod]
        if same:
            return same
    # 2) 同模块优先
    same_mod = [c for c in candidates if info[c].module == caller_mod]
    if same_mod:
        return same_mod
    # 3) 实在无法区分：全部连上（图里能看到歧义）
    return candidates


def focus_subgraph(graph, focus):
    """只保留与 focus 节点上下游可达的节点和边。focus 可写全名或本名。"""
    edges = graph["edges"]
    # 找到匹配的起点
    roots = [d.qualname for d in graph["defs"]
             if d.qualname == focus or d.simplename == focus
             or d.qualname.endswith("." + focus)]
    if not roots:
        return graph, roots
    succ = defaultdict(set)
    pred = defaultdict(set)
    for a, b in edges:
        succ[a].add(b)
        pred[b].add(a)

    keep = set(roots)
    # 下游
    stack = list(roots)
    while stack:
        n = stack.pop()
        for m in succ[n]:
            if m not in keep:
                keep.add(m)
                stack.append(m)
    # 上游
    stack = list(roots)
    while stack:
        n = stack.pop()
        for m in pred[n]:
            if m not in keep:
                keep.add(m)
                stack.append(m)

    new_edges = [(a, b) for a, b in edges if a in keep and b in keep]
    new_defs = [d for d in graph["defs"] if d.qualname in keep]
    return ({"defs": new_defs, "edges": new_edges,
             "qual_set": keep, "errors": graph["errors"]}, roots)


# ---------------- 输出 ----------------

def out_tree(graph, roots):
    edges = graph["edges"]
    succ = defaultdict(list)
    for a, b in edges:
        succ[a].append(b)
    targets = set(b for _, b in edges)
    starts = roots or sorted(d.qualname for d in graph["defs"]
                             if d.qualname not in targets)
    lines = []

    def walk(node, prefix, visited):
        children = sorted(set(succ.get(node, [])))
        for i, c in enumerate(children):
            last = i == len(children) - 1
            branch = "└── " if last else "├── "
            mark = "  (↑递归)" if c in visited else ""
            lines.append(prefix + branch + c + mark)
            if c not in visited:
                walk(c, prefix + ("    " if last else "│   "),
                     visited | {c})

    for s in starts:
        lines.append(s)
        walk(s, "", {s})
        lines.append("")
    return "\n".join(lines) if lines else "(没有发现项目内部的调用关系)"


def out_json(graph):
    return json.dumps({
        "nodes": [{"id": d.qualname, "name": d.simplename,
                   "module": d.module, "class": d.cls,
                   "file": d.file, "line": d.lineno}
                  for d in graph["defs"]],
        "edges": [{"from": a, "to": b} for a, b in graph["edges"]],
    }, ensure_ascii=False, indent=2)


def out_dot(graph):
    info = {d.qualname: d for d in graph["defs"]}
    lines = ["digraph callgraph {",
             '  rankdir=LR;',
             '  node [shape=box, style="rounded,filled", '
             'fontname="Helvetica", fillcolor="#eef3fb"];',
             '  edge [color="#888888"];']
    # 按模块分组成 subgraph cluster
    by_mod = defaultdict(list)
    for d in graph["defs"]:
        by_mod[d.module].append(d)
    for i, (mod, defs) in enumerate(sorted(by_mod.items())):
        lines.append(f'  subgraph cluster_{i} {{')
        lines.append(f'    label="{mod}"; color="#cccccc";')
        for d in defs:
            label = (f"{d.cls}.{d.simplename}" if d.cls else d.simplename)
            lines.append(f'    "{d.qualname}" [label="{label}"];')
        lines.append("  }")
    for a, b in graph["edges"]:
        lines.append(f'  "{a}" -> "{b}";')
    lines.append("}")
    return "\n".join(lines)


def out_html(graph, title):
    nodes = [{"id": d.qualname,
              "label": (f"{d.cls}.{d.simplename}" if d.cls else d.simplename),
              "group": d.module,
              "title": f"{d.qualname}\n{d.file}:{d.lineno}"}
             for d in graph["defs"]]
    edges = [{"from": a, "to": b} for a, b in graph["edges"]]
    data = json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False)
    return _HTML_TEMPLATE.replace("__TITLE__", title).replace("__DATA__", data)


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>调用图 - __TITLE__</title>
<script src="https://unpkg.com/vis-network@9.1.9/standalone/umd/vis-network.min.js"></script>
<style>
  html,body{margin:0;height:100%;font-family:-apple-system,Helvetica,Arial,sans-serif}
  #bar{padding:8px 12px;background:#1e2430;color:#fff;display:flex;gap:10px;align-items:center}
  #bar input{padding:5px 8px;border-radius:5px;border:none;width:240px}
  #bar span{font-size:13px;opacity:.8}
  #net{width:100%;height:calc(100% - 44px)}
  .hint{font-size:12px;opacity:.7}
</style>
</head>
<body>
<div id="bar">
  <strong>__TITLE__</strong>
  <input id="q" placeholder="搜索函数名…回车定位">
  <span id="stat"></span>
  <span class="hint">点击节点：高亮上游(调用它的)=橙 / 下游(它调用的)=蓝</span>
</div>
<div id="net"></div>
<script>
const DATA = __DATA__;
const nodes = new vis.DataSet(DATA.nodes.map(n=>({...n})));
const edges = new vis.DataSet(DATA.edges.map((e,i)=>({id:i,...e,arrows:'to'})));
document.getElementById('stat').textContent =
  DATA.nodes.length + ' 个函数, ' + DATA.edges.length + ' 条调用';
const container = document.getElementById('net');
const network = new vis.Network(container, {nodes, edges}, {
  layout:{improvedLayout:true},
  physics:{stabilization:true, barnesHut:{gravitationalConstant:-8000,springLength:120}},
  nodes:{shape:'box',margin:8,font:{size:14},color:{background:'#eef3fb',border:'#9bb4d6'}},
  edges:{color:{color:'#bbb',highlight:'#666'},smooth:{type:'cubicBezier'}},
  interaction:{hover:true,tooltipDelay:120}
});
// 构建邻接
const succ={},pred={};
DATA.edges.forEach(e=>{(succ[e.from]=succ[e.from]||[]).push(e.to);
                       (pred[e.to]=pred[e.to]||[]).push(e.from);});
function reset(){
  nodes.update(DATA.nodes.map(n=>({id:n.id,color:{background:'#eef3fb',border:'#9bb4d6'}})));
  edges.update(DATA.edges.map((e,i)=>({id:i,color:{color:'#bbb'}})));
}
function bfs(start,map){const seen=new Set(),q=[start];
  while(q.length){const n=q.shift();(map[n]||[]).forEach(m=>{if(!seen.has(m)){seen.add(m);q.push(m);}});}
  return seen;}
network.on('click',p=>{
  reset();
  if(!p.nodes.length)return;
  const id=p.nodes[0];
  const down=bfs(id,succ), up=bfs(id,pred);
  const upd=[];
  down.forEach(n=>upd.push({id:n,color:{background:'#d8e9ff',border:'#3b82f6'}}));
  up.forEach(n=>upd.push({id:n,color:{background:'#ffe7cc',border:'#f59e0b'}}));
  upd.push({id,color:{background:'#fde68a',border:'#d97706'}});
  nodes.update(upd);
});
document.getElementById('q').addEventListener('keydown',e=>{
  if(e.key!=='Enter')return;
  const t=e.target.value.trim().toLowerCase();
  const hit=DATA.nodes.find(n=>n.label.toLowerCase().includes(t)||n.id.toLowerCase().includes(t));
  if(hit){network.selectNodes([hit.id]);network.focus(hit.id,{scale:1.2,animation:true});
          network.emit('click',{nodes:[hit.id]});}
});
</script>
</body>
</html>"""


def main():
    p = argparse.ArgumentParser(
        description="把 Python 文件/目录的调用关系展示出来（零依赖，基于 ast）。")
    p.add_argument("target", help="要分析的 .py 文件或目录")
    p.add_argument("-f", "--format", default="html",
                   choices=["html", "dot", "tree", "json"],
                   help="输出格式 (默认 html)")
    p.add_argument("-o", "--output", help="输出文件路径（不写则打印到终端；html 默认 callgraph.html）")
    p.add_argument("--focus", help="只显示与该函数上下游相关的子图（写本名或全名）")
    p.add_argument("--open", action="store_true", help="生成 html 后用浏览器打开")
    args = p.parse_args()

    if not os.path.exists(args.target):
        sys.exit(f"路径不存在: {args.target}")

    graph = build_graph(args.target)
    roots = []
    if args.focus:
        graph, roots = focus_subgraph(graph, args.focus)
        if not roots:
            print(f"⚠️  没找到名为 '{args.focus}' 的函数，显示全图。", file=sys.stderr)

    if graph["errors"]:
        print(f"⚠️  {len(graph['errors'])} 个文件解析失败（已跳过）:", file=sys.stderr)
        for f, e in graph["errors"][:5]:
            print(f"   {f}: {e}", file=sys.stderr)

    fmt = args.format
    if fmt == "tree":
        content = out_tree(graph, roots)
    elif fmt == "json":
        content = out_json(graph)
    elif fmt == "dot":
        content = out_dot(graph)
    else:
        content = out_html(graph, os.path.abspath(args.target))

    # 决定输出位置
    out = args.output
    if fmt == "html" and not out:
        out = "callgraph.html"

    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(content)
        n = len(graph["defs"])
        e = len(graph["edges"])
        print(f"✅ 已生成 {out}  （{n} 个函数, {e} 条调用）")
        if fmt == "html" and args.open:
            webbrowser.open("file://" + os.path.abspath(out))
        elif fmt == "dot":
            print("   渲染为图片:  dot -Tsvg %s -o callgraph.svg  （需 brew install graphviz）"
                  % out)
    else:
        print(content)


if __name__ == "__main__":
    main()
