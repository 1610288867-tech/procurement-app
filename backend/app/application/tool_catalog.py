"""Agent 工具目录：集中维护模型可见工具与参数契约。

执行、写确认和结果投影仍在 `application.tools`；本模块只回答
“模型能看到哪些工具、每个工具接受什么参数”。二者变更原因不同，因此分开维护。
"""

from __future__ import annotations

from app.domain.enums import RequestStatus
from app.domain.tooling import ToolSpec

#: 一次工具调用最多回多少条 —— **硬上界，不给模型调大的机会**。
#: 20 条已经能回答"我最近提了什么"，而它同时限制了"把整张表拖进上下文"这条路。
MAX_TOOL_ROWS = 20

#: 查制度工具一次最多回几片原文。取 3：制度片段一片 600 字，
#: 3 片已经是 1800 字；再多了会挤掉业务数据的位置，而"答一条规定"通常一片就够。
MAX_POLICY_PASSAGES = 3


def tool_specs(*, include_policy: bool = False) -> list[ToolSpec]:
    """本系统暴露给模型的工具。**每次新建列表**，避免被就地修改。

    刻意只有这几个：工具越多，模型选错的概率越高，而每个工具都要
    有人维护它的权限与上界。**先少而后对，比先多而后乱好。**

    `include_policy` 为真时**追加** `search_policy`（查制度原文）。
    默认不追加：它需要知识库协调者提供检索器，而离线脚本/单测没有那一层 ——
    用默认值可以让"没有知识库"的场景仍然拿到原来那 4 个工具（行为与加它之前一致）。
    """
    specs = [
        ToolSpec(
            name="list_my_purchase_requests",
            description=(
                "列出**当前用户可见的**采购申请（最新在前）。"
                "用于回答『我提过哪些申请』『最近有什么单子』『有没有待审批的』。"
                "只能看到你自己权限范围内的单子。"
            ),
            schema={
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "description": "按状态过滤，不传表示全部",
                        "enum": [item.value for item in RequestStatus],
                    },
                    "limit": {
                        "type": "integer",
                        "description": f"返回条数，1–{MAX_TOOL_ROWS}",
                        "minimum": 1,
                        "maximum": MAX_TOOL_ROWS,
                    },
                    "offset": {
                        "type": "integer",
                        "description": "从最新一条起的偏移量，用于翻页；默认 0",
                        "minimum": 0,
                        "maximum": 100_000,
                    },
                },
            },
        ),
        ToolSpec(
            name="get_purchase_request",
            description=(
                "按**单号**（如 REQ-2026-0001）查一张采购申请的详情、"
                "明细与审批时间线。单号可以从『列出采购申请』的结果里拿到。"
                "只能查你有权限查看的单子。"
            ),
            schema={
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "采购申请单号，形如 REQ-2026-0001",
                        "minLength": 4,
                        "maxLength": 32,
                    }
                },
                "required": ["code"],
            },
        ),
        ToolSpec(
            name="get_purchase_request_by_reference",
            description=(
                "按**列表返回的服务端实体引用**查采购申请详情。"
                "当用户说『上次那张申请』或模型从列表结果继续查详情时，"
                "必须原样传 entity_ref，不要猜测、改写或复制单号。"
                "权限范围与普通详情查询完全相同。"
            ),
            schema={
                "type": "object",
                "properties": {
                    "reference": {
                        "type": "string",
                        "description": (
                            "list_my_purchase_requests 返回的 entity_ref，"
                            "格式为 purchase-request:<UUID>"
                        ),
                        "minLength": 20,
                        "maxLength": 80,
                    }
                },
                "required": ["reference"],
            },
        ),
        ToolSpec(
            name="list_purchase_categories",
            description=(
                "列出当前可用的采购品类及其动态表单字段。"
                "创建采购草稿前必须先调用它获得 category_id 和必填字段。"
                "不会返回审批策略、金额阈值或审批人信息。"
            ),
            schema={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "最多返回多少个品类，1–100",
                        "minimum": 1,
                        "maximum": 100,
                    },
                    "draft_intent": {
                        "type": "object",
                        "description": (
                            "把用户已明确给出的建单意图传入；"
                            "request_text 保留用户原文，系统据此生成确定性 readiness。"
                        ),
                        "properties": {
                            "request_text": {"type": "string", "maxLength": 1000},
                            "category_id": {"type": "string", "maxLength": 64},
                            "title": {"type": "string", "maxLength": 200},
                            "purpose": {"type": "string", "maxLength": 500},
                            "quantity": {"type": "integer", "minimum": 1},
                            "unit": {"type": "string", "maxLength": 20},
                            "unit_price_fen": {"type": "integer", "minimum": 1},
                            "needed_on": {"type": "string", "maxLength": 10},
                        },
                        "additionalProperties": False,
                    },
                },
            },
        ),
        ToolSpec(
            name="preview_purchase_submission",
            description=(
                "对一张**草稿**执行提交预演：返回审批角色/顺序、预算可用额和问题清单。"
                "用于回答『这张单还要谁批』。只读，不提交、不写事件、不占预算。"
            ),
            schema={
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "采购申请单号",
                        "minLength": 4,
                        "maxLength": 32,
                    }
                },
                "required": ["code"],
            },
        ),
        ToolSpec(
            name="list_my_approval_todos",
            description=(
                "列出**现在轮到我审批**的任务。用于回答『我有什么要审的』"
                "『有没有待办』。只列当前这一级、只列你部门范围内的。"
            ),
            schema={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": f"返回条数，1–{MAX_TOOL_ROWS}",
                        "minimum": 1,
                        "maximum": MAX_TOOL_ROWS,
                    }
                },
            },
        ),
        ToolSpec(
            name="create_purchase_draft",
            description=(
                "为当前用户准备一张**完整采购申请草稿**（只建草稿，不提交审批）。"
                "调用前先用 list_purchase_categories 取得 category_id 与表单字段；"
                "缺少数量、单位、单价或必填表单时先向用户澄清，不要猜。"
                "⚠️ 写操作采用两段式：本工具只生成待确认提案，用户确认后才创建。"
            ),
            schema={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "申请标题（事由），例如『采购办公用笔记本电脑 5 台』",
                        "minLength": 2,
                        "maxLength": 200,
                    },
                    "category_id": {
                        "type": "string",
                        "description": "采购品类的 UUID",
                        "minLength": 8,
                        "maxLength": 64,
                    },
                    "reason": {
                        "type": "string",
                        "description": "补充说明（可选）",
                        "maxLength": 500,
                    },
                    "needed_on": {
                        "type": "string",
                        "description": "需求日期，严格 YYYY-MM-DD",
                        "minLength": 10,
                        "maxLength": 10,
                    },
                    "urgency": {
                        "type": "string",
                        "description": "缺省为 NORMAL；只有用户明确要求加急才用 URGENT",
                        "enum": ["NORMAL", "URGENT"],
                    },
                    "form_data": {
                        "type": "object",
                        "description": "按品类 form_fields 填写的动态表单",
                        "properties": {},
                        "additionalProperties": True,
                    },
                    "items": {
                        "type": "array",
                        "description": "采购明细，顺序属于提案内容",
                        "minItems": 1,
                        "maxItems": 100,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 200,
                                },
                                "spec": {"type": "string", "maxLength": 500},
                                "quantity": {
                                    "type": "integer",
                                    "minimum": 1,
                                    "maximum": 1_000_000,
                                },
                                "unit": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 20,
                                },
                                "unit_price_fen": {
                                    "type": "integer",
                                    "minimum": 1,
                                    "maximum": 1_000_000_000,
                                },
                            },
                            "required": [
                                "name",
                                "quantity",
                                "unit",
                                "unit_price_fen",
                            ],
                        },
                    },
                },
                "required": [
                    "title",
                    "category_id",
                    "needed_on",
                    "form_data",
                    "items",
                ],
            },
            mutating=True,
        ),
    ]
    if include_policy:
        # 放在**最后**追加：`to_openai_tools` 的顺序就是提示词里工具的顺序，
        # 而"业务数据工具在前"与用户提问的多数情形一致（制度问答本就走另一条路）。
        specs.append(search_policy_spec())
    return specs


def search_policy_spec() -> ToolSpec:
    """查制度原文的工具（`include_policy=True` 时暴露）。

    ============================ 它为什么值得加 ============================
    加它之前，Agent 的 4 个工具**全是业务数据类**，所以"制度问题"落进 Agent
    就只能诚实地拒答。而路由是按**检索顶分**三档切的，顶分落在 [0.50, 0.70)
    的真制度问题会先被派给 Agent 白跑一轮（见 `_should_use_agent`）——
    更糟的是同类区间里的**业务数据问题**（"我提过哪些采购申请？"0.624）
    在模型没调工具时会落回制度问答，给出答非所问的回答。

    有了这个工具，"模型自己判断这是制度问题"就有了**执行路径**：
    它调 `search_policy`，拿到真实条款，回答的引用能被两层校验验上。
    于是路由不再需要靠一个分不开两类问题的阈值去猜。
    """
    return ToolSpec(
        name="search_policy",
        description=(
            "在**公司制度库**里检索相关条款的原文。"
            "用于回答『规定 / 流程 / 时限 / 金额门槛 / 谁审批 / 禁止什么』这类制度问题，"
            "以及『为什么这么规定』这类依据问题。"
            "返回的是真实制度片段；回答里引用时**必须用片段给出的 [编号]**，"
            "而且要**照抄片段里的数字与时限**，不要自己换算或概括。"
        ),
        schema={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "检索词。用问题里的关键术语（如『紧急采购 事后说明』），"
                        "不要整句照抄，也不要带『请问』之类的修饰"
                    ),
                    "minLength": 2,
                    "maxLength": 200,
                },
                "limit": {
                    "type": "integer",
                    "description": f"返回片段数，1–{MAX_POLICY_PASSAGES}",
                    "minimum": 1,
                    "maximum": MAX_POLICY_PASSAGES,
                },
            },
            "required": ["query"],
        },
    )
