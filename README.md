# callgraph.py

把指定的 Python **文件**或**目录**里的函数调用关系展示出来 —— 类似 Source Insight 的调用层级，但面向 Python，**零第三方依赖**，只用标准库 `ast` 做静态分析。

支持四种输出：交互式网页、Graphviz DOT、终端文本树、JSON。

## 特性

- **输入**：单个 `.py` 文件，或递归整个目录（自动跳过 `.venv` / `.git` / `__pycache__` / `node_modules` / `build` / `dist` 等）
- **交互式 HTML**（默认）：可拖拽布局、搜索框定位函数、**点击节点高亮上下游**（橙 = 调用它的，蓝 = 它调用的），按模块自动分组配色。无需安装 graphviz，浏览器直接看
- **调用解析**：识别 `self.method()`（优先匹配同类方法）、`module.func()`、本模块内函数调用；同名歧义时按 `类 > 模块` 就近原则匹配
- **`--focus`**：抽出某个函数的上下游可达子图，适合在大项目里聚焦一条调用链
- 自动过滤标准库 / 内建 / 第三方库调用，只保留项目内部关系；递归调用在树视图里标记 `(↑递归)`

## 环境要求

- Python 3.6+（无需 `pip install` 任何东西）
- HTML 视图：现代浏览器（图形库通过 CDN 加载，需联网）
- DOT 渲染成图片时才需要：`brew install graphviz`

## 用法

```bash
# 交互式 HTML，生成后自动用浏览器打开（最推荐）
python3 callgraph.py ./your_project --open

# 只看某个函数相关的调用子图（上下游都展开）
python3 callgraph.py ./your_project --focus run --open

# 终端打印调用树
python3 callgraph.py app.py -f tree
python3 callgraph.py ./your_project -f tree --focus main

# 导出 Graphviz DOT（按模块分组成 cluster），再渲染成 SVG
python3 callgraph.py ./your_project -f dot -o graph.dot
dot -Tsvg graph.dot -o graph.svg     # 需 brew install graphviz

# 导出原始关系数据
python3 callgraph.py ./your_project -f json -o graph.json
```

## 参数

| 参数 | 说明 |
|------|------|
| `target` | 要分析的 `.py` 文件或目录（必填） |
| `-f`, `--format` | 输出格式：`html`（默认）/ `dot` / `tree` / `json` |
| `-o`, `--output` | 输出文件路径；不写则打印到终端（`html` 默认写 `callgraph.html`） |
| `--focus NAME` | 只显示与该函数上下游相关的子图，`NAME` 可写本名（`run`）或全名（`pkg.service.Service.run`） |
| `--open` | 生成 HTML 后用默认浏览器打开 |

## HTML 视图操作

- **拖拽**节点 / 画布平移、滚轮缩放
- 顶部**搜索框**输入函数名回车 → 定位并高亮
- **点击节点**：橙色 = 直接/间接调用它的上游，蓝色 = 它调用的下游，黄色 = 当前节点

## 输出示例（tree）

```
main.main
├── pkg.service.Service.run
│   ├── pkg.service.Service.prepare
│   │   └── pkg.utils.fmt
│   └── pkg.utils.log
│       └── pkg.utils.fmt
└── pkg.utils.log
    └── pkg.utils.fmt
```

## 局限

基于 AST 的**静态分析**，看不到运行期的动态行为：

- 经装饰器包装、`getattr` / 反射调用、作为回调 / 高阶函数传递的间接调用，可能漏掉或连错
- 同名方法只能按就近原则猜测目标，无法做完整类型推断

需要"程序实际运行走过的调用路径"时，请改用动态追踪工具（`python -m trace`、`pycallgraph2` 等）。
