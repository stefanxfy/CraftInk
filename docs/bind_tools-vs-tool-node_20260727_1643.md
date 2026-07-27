# bind_tools vs tool_node：LangGraph 中两个"tool"的区别


## 问题

在 LangGraph 的 Reflexion 项目中，`graph.py` 里有这样一段代码：

```python
# draft 节点：绑定工具
initial_chain = actor_prompt_template | model.bind_tools(tools=[AnswerQuestion])

# execute_tools 节点：工具执行
workflow.add_node("execute_tools", tool_node)
```

两个地方都涉及 "tool"，它们有什么区别？

---

## 一句话回答

**`bind_tools` 定义 LLM 的输出格式（不执行），`tool_node` 真正执行函数拿到结果。**

---

## `model.bind_tools(tools=[AnswerQuestion])`

### 作用：告诉 LLM "你可以按这个 schema 输出结构化数据"

`AnswerQuestion` 是一个 Pydantic model，**不是真正能执行的函数**：

```python
class AnswerQuestion(BaseModel):
    answer: str = Field(description="~250 word detailed answer to the question.")
    reflection: Reflection = Field(description="Your reflection on the initial answer.")
    search_queries: list[str] = Field(description="1-3 search queries for researching improvements")
```

`bind_tools` 做的事情：

1. 把 `AnswerQuestion` 的 schema 转成 function-calling 格式发给 LLM
2. LLM 返回时，把响应解析成 `tool_calls=[{name: "AnswerQuestion", args: {answer: "...", reflection: {...}, search_queries: [...]}}]`
3. **不会执行任何东西**——它只是定义了"LLM 应该按什么格式输出"

这是**结构化输出的通道**，不是工具执行。

---

## `tool_node`（execute_tools 节点）

### 作用：真正执行搜索查询，拿到结果

```python
# tools.py
def build_tool_node() -> ToolNode:
    return ToolNode([
        StructuredTool.from_function(run_queries, name=AnswerQuestion.__name__),  # "AnswerQuestion"
        StructuredTool.from_function(run_queries, name=ReviseAnswer.__name__),    # "ReviseAnswer"
    ])
```

`run_queries` 是**真正能执行的函数**：

```python
def run_queries(search_queries: list[str], **kwargs):
    return [_offline_lookup(q) for q in search_queries]  # 真正去搜索
```

`ToolNode` 做的事情：

1. 读取上一条 AIMessage 的 `tool_calls`
2. 按 `tool_call.name` 找到对应的函数（`"AnswerQuestion"` 或 `"ReviseAnswer"` 都指向 `run_queries`）
3. 把 `tool_call.args` 作为参数调用 `run_queries`
4. 把返回值包成 `ToolMessage` 追加到 messages

---

## 对比表

| | `bind_tools` | `tool_node` |
|---|---|---|
| **角色** | 结构化输出的 schema 定义 | 真正执行搜索的函数 |
| **输入** | Pydantic model（数据格式） | Python 函数（实际逻辑） |
| **输出** | AIMessage 里的 tool_calls（LLM 的响应） | ToolMessage（搜索结果） |
| **执行** | 不执行，只定义格式 | 真正调用 `run_queries` |
| **类比** | 考卷的答题卡格式 | 阅卷老师查资料验证答案 |

---

## 数据流串起来看

```
━━━ draft 节点 ━━━
  model.bind_tools([AnswerQuestion])        ← 定义输出格式
    ↓
  LLM 返回: AIMessage(tool_calls=[{
    name: "AnswerQuestion",
    args: {answer: "...", reflection: {...}, search_queries: ["q1", "q2"]}
  }])
    ↓
  PydanticToolsParser 验证 args 符合 AnswerQuestion schema
    ↓
  AIMessage 加入 messages

━━━ execute_tools 节点 ━━━
  ToolNode 读取 AIMessage 的 tool_calls      ← 读取上一步的输出
    ↓
  按 name="AnswerQuestion" 找到 run_queries  ← 真正的函数
    ↓
  调用 run_queries(search_queries=["q1","q2"]) ← 真正执行搜索
    ↓
  返回: ["搜索结果1", "搜索结果2"]
    ↓
  包成 ToolMessage(content="[搜索结果]") 加入 messages

━━━ revise 节点 ━━━
  model.bind_tools([ReviseAnswer])          ← 定义输出格式（带 references）
    ↓
  LLM 看到: 原始问题 + draft答案 + 搜索结果   ← 情景记忆
    ↓
  LLM 返回: AIMessage(tool_calls=[{
    name: "ReviseAnswer",
    args: {answer: "修订版...", references: [...], search_queries: ["q3"]}
  }])
```

---

## 为什么两个名字都叫 "AnswerQuestion"？

`bind_tools` 注册的 schema 名是 `AnswerQuestion.__name__`（即字符串 `"AnswerQuestion"`），LLM 返回的 `tool_call.name` 也是 `"AnswerQuestion"`。

`tool_node` 里用 `StructuredTool.from_function(run_queries, name=AnswerQuestion.__name__)` 注册了同名入口。

`ToolNode` 按 name 匹配分发：看到 `tool_call.name="AnswerQuestion"` → 找到注册的同名函数 `run_queries` → 执行。

两者名字相同是为了**让 ToolNode 能匹配上**，但职责完全不同：一个是 schema 定义，一个是函数执行。

---

## 延伸：和 `with_structured_output` 的关系

Plan-and-Execute 项目用的是另一种方式：

```python
# plan-and-execute：一体化管道
planner = planner_prompt | model.with_structured_output(Plan, method="function_calling")
```

`with_structured_output` 内部也是调 `bind_tools`，但它把解析和验证打包在一起了——解析失败直接抛异常，不支持自定义重试。

Reflexion 用 `bind_tools` + `PydanticToolsParser` 分两步走，中间插入 `ResponderWithRetries` 的重试逻辑：

```python
# reflexion：分步，支持重试
chain = prompt | model.bind_tools(tools=[AnswerQuestion])
responder = ResponderWithRetries(
    runnable=chain,
    validator=PydanticToolsParser(tools=[AnswerQuestion]),
)
```

这就是 Reflexion 不用 `with_structured_output` 的原因——它需要在解析失败时把错误喂回模型重试。
