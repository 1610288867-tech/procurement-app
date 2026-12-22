/** 前端统一 HTTP 客户端。
 *
 * 三条设计决定：
 *
 * 1. **BASE 是空字符串**（同源）。前端请求 /api/... 与 /health/...，由 Vite 的
 *    server.proxy 转发到 8000。所以不需要写死端口、不需要 CORS、
 *    也不需要 credentials: "include"——M3 引入 httpOnly Cookie 时这里一行都不用改。
 *
 * 2. **错误体形状与后端约定死**：
 *      { "error": { "code": "...", "message": "...", "request_id": "..." } }
 *    request_id 会带进错误对象——出错时把它贴出来，在后端日志里搜这 12 个字符
 *    就能还原整条请求链路。
 *
 * 3. **金额一律整数「分」**。所有 *_fen 字段都是分，界面上的"元"只在
 *    `src/lib/money.ts` 里换算——全项目只有那一个文件碰金额单位。
 *
 * 4. **access 令牌过期后静默续期**：access 只有 15 分钟。过期时先打一次
 *    `/auth/refresh` 换新令牌，再把原请求原样重放一遍 —— 用户感知不到，
 *    也不会被莫名其妙踢回登录页。**只重放一次**，续期失败就如实抛 401。
 */

const BASE = "";

export type ApiErrorBody = {
  error?: { code?: string; message?: string; request_id?: string };
};

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
    readonly requestId?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** 这三个路径自己不参与"401 → 续期 → 重放"：
 *  login 的 401 是密码错（不是令牌过期）；
 *  refresh 的 401 说明刷新令牌也没了，再递归问下去就是死循环；
 *  logout 无论如何都该成功结束。 */
const AUTH_PATHS = new Set([
  "/api/v1/auth/login",
  "/api/v1/auth/refresh",
  "/api/v1/auth/logout",
]);

function send(path: string, init: RequestInit): Promise<Response> {
  // ⚠️ `...init` **必须放在最前面**。
  // 对象字面量里后面的键会覆盖前面的：把 `...init` 写在 `headers` 之后，
  // 调用方传进来的 headers（例如 M5 的 Idempotency-Key）会把默认的
  // `Content-Type: application/json` 整个顶掉 —— 于是后端按表单去解析请求体，
  // 报一句 "Input should be a valid dictionary or object to extract fields from"（422），
  // 而前端看起来完全正常。实测踩过：只有带自定义头的接口会中招。
  //
  // ============================ 上传时不能带 Content-Type ============================
  // multipart 的 `Content-Type` 里必须带 boundary，而 boundary 是浏览器生成随机串时
  // 才知道的。所以传 `FormData` 时**一个字符都不能写**：
  //
  //     headers: { "Content-Type": "" }         ✗ 浏览器真的发一个空 Content-Type，
  //                                                后端 multipart 解析失败 → 422 "file: Field required"
  //     headers.delete("Content-Type")          ✓ 浏览器自己填 multipart/form-data; boundary=…
  //
  // **空字符串不等于"没设置"** —— 这条实测踩过（三种写法对比：empty-string → 422、
  // 不传 headers → 201、`Headers.delete()` → 201）。
  const headers = new Headers(init.headers);
  if (init.body instanceof FormData) {
    headers.delete("Content-Type");
  } else if (!headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  return fetch(`${BASE}${path}`, {
    ...init,
    // 同源时浏览器本来就会带 Cookie，写出来是为了 M10 前后端分源时不漏掉。
    // 另外它也是 M3 的 httpOnly Cookie 能生效的前提。
    credentials: "same-origin",
    headers,
  });
}

/** 同一时刻只允许有一次续期在飞。
 *
 * 页面一打开往往会并发好几个查询，它们会在同一瞬间一起拿到 401；
 * 不合并的话就会同时打四五次 `/auth/refresh`，既浪费又容易互相踩。
 */
let refreshing: Promise<boolean> | null = null;

/** 换一张新的 access 令牌（**单飞**：同一时刻最多一次在飞）。
 *
 * 导出给复用方（如 Chat.tsx 的流式提问，`request()` 的 JSON 解出路径覆盖不了它）：
 * 各自手写一份就会在"并发 401"时打出多次 /auth/refresh，互相踩。
 * 失败一律返回 `false`，让调用方看到原本那个 401。
 */
export function refreshAccessToken(): Promise<boolean> {
  if (!refreshing) {
    const started = (async () => {
      try {
        const response = await fetch(`${BASE}/api/v1/auth/refresh`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
        });
        return response.ok;
      } catch {
        // 后端不可达之类的情况：当作续期失败，让调用方看到原本的 401
        return false;
      }
    })();
    refreshing = started;
    // 收尾时把单飞标志清掉，下一次真的过期还能再续一次。
    // 这里用 doRefresh 自己的 promise，不返回它，避免调用方拿到未处理的拒绝。
    void started.finally(() => {
      if (refreshing === started) refreshing = null;
    });
  }
  return refreshing;
}

/** 发一次请求并处理 401 → 静默续期 → 重放，返回**原始 Response**。
 *
 * `request()` 的传输层就是它：错误统一与 JSON 解出留在 request()，
 * 这里只保留 Cookie / 同源 / 续期重放这些横向语义。
 *
 * 导出用途：`contract.ts` 把 hey-api 生成的客户端（src/api/generated）
 * 绑定到这条传输路径 —— 契约类型归生成代码管，运行时行为与手写 api 一致。
 */
export async function sendWithRenewal(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  let response = await send(path, init);

  if (response.status === 401 && !AUTH_PATHS.has(path)) {
    if (await refreshAccessToken()) {
      response = await send(path, init);
    }
  }

  return response;
}

/** 会话彻底失效（续期也救不回来的 401）时的统一出口。
 *
 * 整页跳转到 /login：内存里的查询缓存随页面卸载一起清空 ——
 * 这正是要的效果（换账号登录后不能先看到上一个账号的数据，见 useAuth 的说明）。
 * 已经在 /login 时不跳（登录口令输错的 401 不能把用户踢来踢去）。
 */
function handleSessionExpired(): void {
  // node 环境（单元测试）没有 window：跳过跳转，401 照常抛给调用方。
  if (typeof window === "undefined") return;
  if (window.location.pathname !== "/login") {
    window.location.assign("/login?expired=1");
  }
}

/** 发一次请求并解出 JSON。
 *
 * **导出**出去的用途：`fulfillment.ts`（M10 履约链）需要用它拼路由。
 * 那条链一次加了 17 条路由，全堆进本文件会让它变成"什么都往里塞"的地方 ——
 * 而它承担的本来就是鉴权续期、上传进度、统一错误体这些**横向**职责。
 * 分部委之后，横的东西留在这里，竖的业务各自成文件。
 */
export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await sendWithRenewal(path, init);

  if (!response.ok) {
    // 续期之后**仍然**是 401 = 会话彻底失效。统一出口跳 /login：
    // 不做这个的话，access + refresh 双过期的用户会停在一个"看起来已登录"的页面上，
    // 每个操作各报一次 401（2026-12-20 审查）。
    // ⚠️ `/api/v1/auth/*` 除外：`/me` 的 401 是路由守卫的**常规流程**
    //（守卫自己会带着 state.from 软跳到 /login）；在这里整页跳转会把
    // state 冲掉，登录后只能回首页，"回到原来想去的页面"就断了（实测踩到）。
    if (response.status === 401 && !path.startsWith("/api/v1/auth/")) handleSessionExpired();
    const body = (await response.json().catch(() => ({}))) as ApiErrorBody;
    // 后端不可达时，Vite 代理会返回**空响应体的 500**，而不是连接错误。
    // 不特判的话页面只会显示"请求失败：500"，完全看不出是后端没启动。
    const unreachable = !body.error && [500, 502, 503, 504].includes(response.status);
    throw new ApiError(
      body.error?.message ??
        (unreachable
          ? `请求失败：${response.status} —— 后端可能没启动（先确认 uvicorn 在 8000 端口跑着）`
          : `请求失败：${response.status}`),
      response.status,
      body.error?.code,
      body.error?.request_id,
    );
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/**
 * 从 `Content-Disposition` 里取回文件名（M9 下载用）。
 *
 * 后端按 RFC 5987 发两个：
 *
 *     filename="dsh-probe-???.pdf"; filename*=UTF-8''dsh-probe-%E6%8A%A5%E4%BB%B7%E5%8D%95.pdf
 *
 * **优先取 `filename*`**：`filename=` 那份是给老客户端兜底的 ASCII 版，
 * 中文会被替换成 `?`（音译不了就只能这样），拿它当文件名等于把用户的中文名丢掉。
 *
 * 解析失败返回 null，由调用方回落到"列表里那个原始文件名" ——
 * 下载文件名不该成为一个能阻断下载的理由。
 */
export function filenameFromDisposition(header: string | null): string | null {
  if (!header) return null;

  const extended = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (extended?.[1]) {
    try {
      return decodeURIComponent(extended[1].trim());
    } catch {
      // 百分号编码残缺（理论上不会发生）：别在这里抛，往下走回落逻辑
    }
  }

  const plain = /filename="([^"]*)"/i.exec(header);
  if (plain?.[1]) return plain[1];
  return null;
}

// ------------------------------------------------------- 上传进度（M9 进度条）

/** 上传进度注册表。
 *
 * ============================ 为什么需要它 ============================
 * **`fetch` 没有上传进度。** 想在界面上显示"传到 40% 了"只有两条路：
 * 换 `XMLHttpRequest`（它有 `upload.onprogress`），或者把文件切片自己拼。
 * 10 MB 以内用前者就够，也不用多引一个依赖。
 *
 * ============================ 为什么是注册表而不是回调参数 ============================
 * 进度是**随时间连续变化的值**，天生适合"订阅"而不是"回调一次"：
 * 组件按上传令牌订阅，XHR 每次推进就通知一次。
 * 把回调当参数传进 `uploadAttachment` 的话，它就成了这个 API 的一部分，
 * 而本模块其余部分（`request()`）对"进度"一无所知 —— 不该为一次上传破例。
 *
 * 用法见 `AttachmentSection`：`newUploadToken()` → `onUploadProgress()` → 上传 → 退订。
 */
type ProgressListener = (percent: number) => void;

const progressListeners = new Map<string, Set<ProgressListener>>();

function notifyProgress(token: string, percent: number) {
  const listeners = progressListeners.get(token);
  if (!listeners) return;
  for (const listener of listeners) listener(percent);
}

let uploadTokenSeq = 0;

export function newUploadToken(): string {
  uploadTokenSeq += 1;
  return `upload-${uploadTokenSeq}`;
}

export function onUploadProgress(token: string, listener: ProgressListener): void {
  const listeners = progressListeners.get(token) ?? new Set<ProgressListener>();
  listeners.add(listener);
  progressListeners.set(token, listeners);
}

export function offUploadProgress(token: string, listener: ProgressListener): void {
  const listeners = progressListeners.get(token);
  if (!listeners) return;
  listeners.delete(listener);
  // 最后一个订阅者走了就把这条记录删掉：留着就是内存泄漏（每次上传一个键）
  if (listeners.size === 0) progressListeners.delete(token);
}

/** 用 XHR 发一次 multipart 上传，并沿途上报进度。
 *
 * 为什么不复用 `request()`：那条路是围绕 `fetch` 写的，而进度上报**必须**用 XHR。
 * 但 401 → 静默续期 → 重放这条横向语义与 `request()` **同口径**（2026-12-21 补齐）：
 * 收到 401 先续期，成功后用**同一份 FormData** 重发一次（multipart 可重读；
 * XHR 不能复用实例，所以 attempt() 每次新建），仍 401 才跳登录。
 * 上一版"不含续期，用户重试一次即可"的取舍其实做不到 —— 重试走的还是
 * 同一条不续期的路径，带的还是过期 Cookie，照样 401。
 */
function uploadWithProgress(
  path: string,
  body: FormData,
  token: string,
): Promise<Attachment> {
  /** 发一次 XHR，返回状态与解析好的响应体。网络中断/用户取消仍然 reject。 */
  const attempt = () =>
    new Promise<{ status: number; parsed: unknown }>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${BASE}${path}`);
      xhr.withCredentials = true; // 同源也会带 Cookie，写出来是为了 M10 前后端分源
      // ⚠️ **绝对不要 `setRequestHeader("Content-Type", …)`**：multipart 的
      // Content-Type 里必须带 boundary，浏览器自己会填。手写（哪怕写空串）
      // 都会让后端解析失败 → 422 "file: Field required"。实测踩过，与 `send()` 里那条同源。

      xhr.upload.addEventListener("progress", (event) => {
        if (!event.lengthComputable) return;
        // 到 100% 只是"字节发出去了"，响应还没回来 —— 界面上的措辞要区分这两段，
        // 所以这里报的是**上传**进度，收尾由调用方的 pending 状态表达。
        notifyProgress(token, Math.round((event.loaded / event.total) * 100));
      });

      xhr.addEventListener("load", () => {
        let parsed: unknown;
        try {
          parsed = JSON.parse(xhr.responseText);
        } catch {
          parsed = {};
        }
        resolve({ status: xhr.status, parsed });
      });

      xhr.addEventListener("error", () =>
        reject(new ApiError("上传失败：网络中断（后端可能没启动）", 0)),
      );
      xhr.addEventListener("abort", () => reject(new ApiError("上传已取消", 0)));

      xhr.send(body);
    });

  return (async () => {
    let { status, parsed } = await attempt();
    if (status === 401 && (await refreshAccessToken())) {
      ({ status, parsed } = await attempt());
    }
    if (status >= 200 && status < 300) {
      return parsed as Attachment;
    }
    const errorBody = (parsed ?? {}) as ApiErrorBody;
    if (status === 401) handleSessionExpired();
    throw new ApiError(
      errorBody.error?.message ?? `上传失败：${status}`,
      status,
      errorBody.error?.code,
      errorBody.error?.request_id,
    );
  })();
}

// ------------------------------------------------------------------ 类型

export type HealthReady = { status: string; database: string };

/** AI 依赖状态（H-003）：公开接口只含布尔 / 模型名 / 枚举原因，不含 URL 与密钥。 */
export type AiDependencyStatus = {
  configured?: boolean;
  mode?: "remote" | "local";
  provider?: string;
  model: string | null;
  reachable: boolean | null;
  model_present: boolean | null;
  detail: string;
  latency_ms: number | null;
};

export type AiStatus = {
  status: "ok" | "degraded";
  checked_at: string;
  cached: boolean;
  llm: AiDependencyStatus;
  embedding: AiDependencyStatus;
};

/** 供应商。**类型改由 OpenAPI 生成供给**（SupplierOut，见 src/api/generated）：
 *  后端字段一变，重新生成就会把差异暴露给 tsc 与 CI 的契约漂移检查，
 *  不再靠人眼对字段 —— 这是契约改造后第一个改由契约供给的类型（2026-12）。
 *  名字保持 `Supplier`，页面导入处一行不用动。 */
import type {
  AppBoundariesHttpApprovalsRequestSummaryOut,
  ApprovalStepIn,
  ApprovalStepPreviewOut,
  AttachmentOut,
  BudgetBoardOut,
  BudgetOut,
  BudgetPreviewOut,
  BudgetTransactionOut,
  CategoryOut,
  ClauseOut,
  DecisionOut,
  DecisionDetailOut,
  DecisionReplayOut,
  DepartmentOut,
  DeviationOut,
  EventOut,
  FlowOut,
  PolicyDeviationAnalysisOut,
  PolicyDeviationExplanationOut,
  PolicyDeviationReadModelOut,
  ItemIn,
  ItemOut,
  PolicySimulationOut,
  RequestDetailOut,
  RequestOut,
  SubmissionIssueOut,
  SubmissionPreviewOut,
  SupplierOut,
  TaskDetailOut,
  TaskOut,
  TodoItemOut,
  AppBoundariesHttpAuthUserOut,
} from "./generated/types.gen";

/** 当前登录账号。**没有 password_hash**；角色词表由后端 UserOut 供给（批次 5）。 */
export type Account = AppBoundariesHttpAuthUserOut;

export type Supplier = SupplierOut;

/** 部门。类型改由 OpenAPI 生成供给（DepartmentOut，2026-12-03 批次 1）。 */
export type Department = DepartmentOut;

export type ApprovalRole =
  | "DEPT_MANAGER"
  | "DEPT_HEAD"
  | "PROCUREMENT"
  | "FINANCE"
  | "GM";

export type ApprovalStep = ApprovalStepIn;

export type ApprovalPolicy = {
  steps: ApprovalStep[];
  skip_when_framework_contract?: boolean | null;
  urgency_extra_step?: ApprovalStep | null;
};

/** 品类。其余字段由契约供给；approval_policy 保持手写 DSL 类型——
 *  它同时服务「策略编辑器构造请求」与「列表解析」两侧，语义比生成侧的
 *  Record 更强（2026-12-03 批次 1：后端 CategoryOut.approval_policy 已结构化，
 *  结构上与 ApprovalPolicy 兼容）。 */
export type Category = Omit<CategoryOut, "approval_policy"> & {
  approval_policy: ApprovalPolicy;
};

/** 预算。类型改由 OpenAPI 生成供给（BudgetOut）——version 已在后端收紧为必填，
 *  乐观锁处不用处理 undefined（2026-12-03 批次 1）。 */
export type Budget = BudgetOut;

/** 看板行 = 预算 + 部门名 + 品类名（BudgetBoardOut）。
 *  名字由后端带出来：财务没有"列出全部部门 / 品类"的权限（那是管理员接口）。 */
export type BudgetBoardRow = BudgetBoardOut;

/** 采购申请状态（M5 四个，M6 加两个，M10 履约链六个；口径⑤于 2026-12-21 加 TERMINATED 终态）。
 *
 * 每加一个状态都要同步 `components/ui.tsx` 的徽章与 `RequestTimeline.tsx` 的
 * 时间线文案 —— 三处不一致时，同一个状态会显示成两个词。
 *
 * 加类型不等于加了界面：8.2–8.4 只做了后端，
 * 前端还没有"下单 / 收货 / 收票 / 付款 / 归档"的页面（那是 M10 前端的事）。
 * 但类型必须跟上 —— 后端已经在返回这些状态了，
 * 类型里没有它，将来写页面时 `switch` 会漏掉它们，而 TS 不会提醒。
 */
export type RequestStatus =
  | "DRAFT"
  | "IN_APPROVAL"
  | "DISCARDED"
  | "WITHDRAWN"
  | "SOURCING"
  | "REJECTED"
  | "AWARDED"
  | "ORDERED"
  | "RECEIVED"
  | "INVOICED"
  | "PAID"
  | "CLOSED"
  | "TERMINATED";

export type RequestUrgency = "NORMAL" | "URGENT";

/** 申请主单/明细/事件/详情：类型改由 OpenAPI 生成供给（2026-12-03 批次 2）。
 *  金额一律「分」—— 名字里带 _fen，界面上的「元」只在 money.ts 换算。
 *  status/urgency 的字面量联合来自后端 Literal 收紧后的生成结果。 */
export type PurchaseRequest = RequestOut;

export type PurchaseItem = ItemOut;

export type RequestEvent = EventOut;

export type RequestDetail = RequestDetailOut;

// ------------------------------------------------ 附件（M9）

/** 附件用途。是**给人看的分类**，不参与任何校验判定。 */
export type AttachmentKind =
  | "QUOTATION"
  | "CONTRACT"
  | "INVOICE"
  | "RECEIPT"
  | "OTHER";

export const ATTACHMENT_KIND_LABEL: Record<AttachmentKind, string> = {
  QUOTATION: "报价单",
  CONTRACT: "合同",
  INVOICE: "发票",
  RECEIPT: "验收单",
  OTHER: "其他",
};

/** 附件元数据。
 *
 * **没有 `storage_key`**：那是服务端的存储细节，后端刻意不返回它。
 * 磁盘上的文件名由服务端生成（UUID），与 `original_filename` 无关 ——
 * 后者只用来显示。
 */
export type Attachment = AttachmentOut;

export type ItemInput = ItemIn;

// ------------------------------------------------ 审批（M6）

/** 审批任务状态。

 * **刻意没有"还没轮到"这一档**：那件事由审批流的 `current_step_order` 表达。
 * 同一个概念存两处（流说第 3 级、任务说自己在等）必然漂移，所以任务词表保持五档，
 * 界面上的"未开始 ○"是**算出来的**，不是另一个状态。
 */
export type ApprovalTaskStatus =
  | "PENDING"
  | "APPROVED"
  | "REJECTED"
  | "CANCELLED";

export type ApprovalMode = "SINGLE" | "ALL";

export type ApprovalTask = TaskOut;

/** 待办列表里的申请摘要（金额、申请人、品类一次 JOIN 带出）——契约供给（批次 2）。 */
export type RequestSummary = AppBoundariesHttpApprovalsRequestSummaryOut;

export type TodoItem = TodoItemOut;

export type TaskDetail = TaskDetailOut;

export type ApprovalFlow = FlowOut;

export type DecisionResult = DecisionOut;

/** 内控决策工作台（阶段 3）。类型全部由 OpenAPI 生成供给。 */
export type Clause = ClauseOut;
export type DecisionDetail = DecisionDetailOut;
export type DecisionReplay = DecisionReplayOut;
export type PolicyDeviationReport = DeviationOut;
export type PolicyDeviationAnalysis = PolicyDeviationAnalysisOut;
export type PolicyDeviationExplanation = PolicyDeviationExplanationOut;
export type PolicyDeviationReadModel = PolicyDeviationReadModelOut;
export type PolicySimulation = PolicySimulationOut;

// ------------------------------------------------ 预算看板（M7）

export type SubmissionIssueArea = SubmissionIssueOut["area"];

export type SubmissionIssue = SubmissionIssueOut;

export type SubmissionPreviewStep = ApprovalStepPreviewOut;

export type SubmissionPreviewBudget = BudgetPreviewOut;

export type SubmissionPreview = SubmissionPreviewOut;

export type ControlSectionStatus =
  | "OK"
  | "NOT_PRESENT"
  | "NOT_PERMITTED"
  | "DETACHED";

export type ControlSection<T = unknown> = {
  status: ControlSectionStatus;
  data: T | null;
};

/** 事件 Releases 的一行（后端 `_release_row` 的形状；添加项 9 金额上屏用）。 */
export type ControlReleaseRow = {
  id: string;
  request_id: string;
  event_type: string;
  from_status: string | null;
  to_status: string | null;
  actor_id: string;
  payload: Record<string, unknown>;
  created_at: string;
};

/** 管理员账号列表的一行（审查添加项 2；响应不含任何口令/哈希）。 */
export type AdminUserRow = {
  id: string;
  username: string;
  full_name: string;
  department_id: string | null;
  roles: string[];
  active: boolean;
  created_at: string;
};

/** 一条被拒留痕（M14 写入 + 审查添加项 3 的只读面）。 */
export type DeniedAttemptRow = {
  id: string;
  occurred_at: string;
  request_id: string | null;
  actor_id: string | null;
  actor_role: string | null;
  method: string;
  path: string;
  status_code: number;
  code: string;
  detail: string;
};

export type ControlEvidence = {
  schema_version: string;
  generated_at: string;
  record: {
    request: ControlSection<Record<string, unknown>>;
    sourcing: ControlSection<Record<string, unknown>>;
    fulfillment: ControlSection<Record<string, unknown>>;
    approval: ControlSection<Record<string, unknown>>;
    attachments: ControlSection<Record<string, unknown>[]>;
    invoices: ControlSection<Record<string, unknown>[]>;
    payments: ControlSection<Record<string, unknown>[]>;
    refunds: ControlSection<Record<string, unknown>[]>;
    match: ControlSection<Record<string, unknown>>;
    budget: ControlSection<Record<string, unknown>>;
  };
  releases: ControlReleaseRow[];
};

/** 预算流水类型（BudgetTransactionOut）。三类合起来必须能还原预算的每一次变动；
 *  `RELEASE` 有两种来源：驳回/撤回的全额释放，以及付款时"预留 − 实付"的差额。
 *  kind 的字面量联合由后端 Literal 收紧后生成供给（2026-12-03 批次 1）。 */
export type BudgetTransactionKind = BudgetTransactionOut["kind"];

export type BudgetTransaction = BudgetTransactionOut;

// ------------------------------------------------------------------ 接口

/** 全链路跟踪的阶段（2026-12-02 阶段二.4）。五档状态由后端统一派生。 */
export type TrackingStage = {
  key: string;
  title: string;
  state: string;
  detail: string;
};

/** GET /requests/{id}/tracking 的只读汇总（阶段 + 三单金额对照）。 */
export type TrackingView = {
  request: { code: string; status: string } & Record<string, unknown>;
  stages: TrackingStage[];
  approval: { flow_status: string | null; current_step_order: number | null; tasks: unknown[] };
  match: {
    order_amount_fen: number | null;
    invoice_amount_fen: number | null;
    paid_amount_fen: number | null;
    invoice_matches_order: boolean | null;
    paid_matches_invoice: boolean | null;
  };
};

// ------------------------------------------------------------------ 接口

export const api = {
  /** 全链路跟踪（只读）：申请→审批→询价定标→订单→收货→发票→付款。 */
  tracking: (requestId: string) =>
    request<TrackingView>(`/api/v1/requests/${requestId}/tracking`),
  live: () => request<{ status: string }>("/health/live"),
  ready: () => request<HealthReady>("/health/ready"),
  aiStatus: () => request<AiStatus>("/health/ai"),

  // 认证（M3）。令牌在 httpOnly Cookie 里，前端**读不到也不算不碰**。
  me: () => request<Account>("/api/v1/auth/me"),
  login: (body: { username: string; password: string }) =>
    request<Account>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  logout: () => request<void>("/api/v1/auth/logout", { method: "POST" }),

  // 公开只读
  listSuppliers: () => request<Supplier[]>("/api/v1/suppliers"),
  // 全量清单（含停用/资质过期）：采购 / 财务 / 管理员 —— 供应商绩效页的下拉数据源
  listAllSuppliers: () => request<Supplier[]>("/api/v1/suppliers/all"),
  listDepartments: () => request<Department[]>("/api/v1/departments"),
  listCategories: () => request<Category[]>("/api/v1/categories"),

  // 管理员（M3 起会带权限）

  // ---- 账号生命周期（审查添加项 2，2026-12-22；仅 ADMIN，写审计）----
  adminListUsers: (
    q: string,
    limit = 50,
    offset = 0,
  ) =>
    request<{ items: AdminUserRow[]; total: number }>(
      `/api/v1/admin/users?q=${encodeURIComponent(q)}&limit=${limit}&offset=${offset}`,
    ),
  adminUpdateUser: (
    id: string,
    body: {
      full_name?: string;
      roles?: string[];
      department_id?: string | null;
    },
  ) =>
    request<AdminUserRow>(`/api/v1/admin/users/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  adminDisableUser: (id: string) =>
    request<AdminUserRow>(`/api/v1/admin/users/${id}/disable`, { method: "POST" }),
  adminEnableUser: (id: string) =>
    request<AdminUserRow>(`/api/v1/admin/users/${id}/enable`, { method: "POST" }),
  adminResetUserPassword: (id: string, password: string) =>
    request<AdminUserRow>(`/api/v1/admin/users/${id}/reset-password`, {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  /** 被拒留痕（审查添加项 3，2026-12-22）：谁、什么时候、想干什么、为什么被拒。 */
  adminListDeniedAttempts: (
    path: string,
    code: string,
    limit = 20,
    offset = 0,
  ) => {
    const search = new URLSearchParams();
    if (path) search.set("path", path);
    if (code) search.set("code", code);
    search.set("limit", String(limit));
    search.set("offset", String(offset));
    return request<{ items: DeniedAttemptRow[]; total: number }>(
      `/api/v1/admin/audit/denied?${search.toString()}`,
    );
  },
  adminListSuppliers: () => request<Supplier[]>("/api/v1/admin/suppliers"),
  adminCreateSupplier: (body: {
    name: string;
    code: string;
    qualification_expires_at?: string | null;
  }) => request<Supplier>("/api/v1/admin/suppliers", { method: "POST", body: JSON.stringify(body) }),
  adminDisableSupplier: (id: string, reason: string) =>
    request<{ ok: boolean }>(`/api/v1/admin/suppliers/${id}/disable`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),

  adminCreateDepartment: (body: { name: string; code: string }) =>
    request<Department>("/api/v1/admin/departments", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  adminListCategories: () => request<Category[]>("/api/v1/admin/categories"),
  adminCreateCategory: (body: {
    name: string;
    code: string;
    form_schema?: Record<string, unknown>;
    approval_policy: ApprovalPolicy;
  }) =>
    request<Category>("/api/v1/admin/categories", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  adminUpdateApprovalPolicy: (
    id: string,
    approvalPolicy: ApprovalPolicy,
    expectedVersion: number,
  ) =>
    request<Category>(`/api/v1/admin/categories/${id}/approval-policy`, {
      method: "PUT",
      body: JSON.stringify({
        approval_policy: approvalPolicy,
        expected_version: expectedVersion,
      }),
    }),

  adminListBudgets: () => request<Budget[]>("/api/v1/admin/budgets"),
  adminCreateBudget: (body: {
    department_id: string;
    category_id: string;
    year: number;
    amount_fen: number;
  }) =>
    request<Budget>("/api/v1/admin/budgets", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  adminUpdateBudget: (
    id: string,
    body: { amount_fen: number; expected_version: number },
  ) =>
    request<Budget>(`/api/v1/admin/budgets/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  // ------------------------------------------------ 采购申请（M5）
  listRequests: (params: { status?: RequestStatus; limit?: number; offset?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.status) query.set("status", params.status);
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.offset !== undefined) query.set("offset", String(params.offset));
    const suffix = query.toString() ? `?${query}` : "";
    return request<{ items: PurchaseRequest[]; total: number }>(
      `/api/v1/requests${suffix}`,
    );
  },
  getRequest: (id: string) => request<RequestDetail>(`/api/v1/requests/${id}`),
  createRequest: (body: {
    category_id: string;
    title: string;
    reason?: string | null;
    urgency?: RequestUrgency;
    form_data?: Record<string, unknown>;
    needed_on?: string | null;
  }) =>
    request<PurchaseRequest>("/api/v1/requests", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  patchRequest: (
    id: string,
    body: {
      version: number;
      title?: string;
      reason?: string | null;
      urgency?: RequestUrgency;
      category_id?: string;
      form_data?: Record<string, unknown>;
      needed_on?: string | null;
    },
  ) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  replaceItems: (id: string, version: number, items: ItemInput[]) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}/items`, {
      method: "PUT",
      body: JSON.stringify({ version, items }),
    }),
  /** 合并保存草稿（2026-12-22）：题面 + 明细一次提交，后端同一事务，不留半截草稿。 */
  saveDraft: (
    id: string,
    body: {
      version: number;
      title: string;
      reason: string | null;
      urgency: RequestUrgency;
      form_data: Record<string, unknown>;
      needed_on: string | null;
      items: ItemInput[];
    },
  ) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}/draft`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  /** 提交 / 撤回：**必须带幂等键**（重复执行会改变结果的动作）。 */
  submitRequest: (id: string, version: number, idempotencyKey: string) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}/submit`, {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ version }),
    }),
  withdrawRequest: (id: string, version: number, idempotencyKey: string) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}/withdraw`, {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ version }),
    }),
  discardRequest: (id: string, version: number) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}/discard`, {
      method: "POST",
      body: JSON.stringify({ version }),
    }),
  /** 终止两步（口径⑤，2026-12-21）：采购发起（不改状态）、财务确认（关单+释放预留）。 */
  requestTermination: (id: string, reason: string, idempotencyKey: string) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}/termination`, {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ reason }),
    }),
  confirmTermination: (id: string, version: number, idempotencyKey: string) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}/termination/confirm`, {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ version }),
    }),
  /** 复制为新草稿（添加项 4）：从已撤回/已驳回/已丢弃/已终止的申请带品类/加急/明细。 */
  copyAsDraft: (id: string) =>
    request<PurchaseRequest>(`/api/v1/requests/${id}/copy`, { method: "POST" }),
  submissionPreview: (id: string) =>
    request<SubmissionPreview>(`/api/v1/requests/${id}/submission-preview`),
  controlEvidence: (id: string) =>
    request<ControlEvidence>(`/api/v1/requests/${id}/control-evidence`),

  // ------------------------------------------------ 内控决策工作台（阶段 3）
  /** 偏差报告只读；后端已把未锚定/未知/不可核查/实际评估分开。 */
  policyDeviations: () => request<PolicyDeviationReport>("/api/v1/admin/policy/deviations"),
  /** 偏差解释证据卡：只读事实，LLM 只能解释这里给出的事实。 */
  policyDeviationAnalysis: () =>
    request<PolicyDeviationAnalysis>("/api/v1/admin/policy/deviations/analysis"),
  /** 阶段 5 读模型：审批事件确定性刷新；null 表示尚无投影。 */
  policyDeviationReadModel: () =>
    request<PolicyDeviationReadModel | null>(
      "/api/v1/admin/policy/deviations/read-model",
    ),
  /** LLM 只归纳 5A 证据卡；输出过形状与单号白名单校验。 */
  explainPolicyDeviations: () =>
    request<PolicyDeviationExplanation>("/api/v1/admin/policy/deviations/explain", {
      method: "POST",
      body: JSON.stringify({}),
    }),
  listClauses: (limit = 200) =>
    request<{ rows: Clause[]; pending: number }>(`/api/v1/admin/clauses?limit=${limit}`),
  confirmClause: (clauseId: string) =>
    request<Clause>(`/api/v1/admin/clauses/${clauseId}/confirm`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  /** 只读模拟候选策略；结果里有 issue 时发布必须阻断。 */
  simulateApprovalPolicy: (categoryId: string, approvalPolicy: ApprovalPolicy) =>
    request<PolicySimulation>(
      `/api/v1/admin/categories/${categoryId}/approval-policy/simulate`,
      {
        method: "POST",
        body: JSON.stringify({ approval_policy: approvalPolicy }),
      },
    ),
  /** 决策详情与重放走申请可见范围；重放不写业务状态。 */
  decision: (requestId: string) =>
    request<DecisionDetail>(`/api/v1/requests/${requestId}/decision`),
  replayDecision: (requestId: string) =>
    request<DecisionReplay>(`/api/v1/requests/${requestId}/decision/replay`, {
      method: "POST",
      body: JSON.stringify({}),
    }),

  // ------------------------------------------------ 审批（M6）
  /** 我的待办。**后端只返回"当前这一级"** —— 还没轮到的高级别不会出现。 */
  listTodo: (params: { limit?: number; offset?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.offset !== undefined) query.set("offset", String(params.offset));
    const suffix = query.toString() ? `?${query}` : "";
    return request<{ items: TodoItem[]; total: number }>(
      `/api/v1/approvals/tasks${suffix}`,
    );
  },
  getTask: (id: string) => request<TaskDetail>(`/api/v1/approvals/tasks/${id}`),
  /** 认领（抢单）。只有未认领的**或签**任务能被认领：会签建单时就指定了人。 */
  claimTask: (id: string, version: number) =>
    request<ApprovalTask>(`/api/v1/approvals/tasks/${id}/claim`, {
      method: "POST",
      body: JSON.stringify({ version }),
    }),
  approveTask: (id: string, version: number, comment?: string | null) =>
    request<DecisionResult>(`/api/v1/approvals/tasks/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ version, comment: comment || null }),
    }),
  /** 驳回：**意见必填** —— 它是申请人唯一能看到的理由。 */
  rejectTask: (id: string, version: number, comment: string) =>
    request<DecisionResult>(`/api/v1/approvals/tasks/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ version, comment }),
    }),
  /** 审批链进度：申请人与审批人都能看（卡在谁那里一眼可见）。 */
  getRequestFlow: (requestId: string) =>
    request<ApprovalFlow>(`/api/v1/approvals/requests/${requestId}/flow`),

  // ------------------------------------------------ 预算看板（M7，只读）
  /** 全部预算（财务 / 管理员）。**只读** —— 改预算仍然只走 /admin/budgets。 */
  listBudgets: (params: { year?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.year !== undefined) query.set("year", String(params.year));
    const suffix = query.toString() ? `?${query}` : "";
    return request<BudgetBoardRow[]>(`/api/v1/budgets${suffix}`);
  },
  /** 预算流水（新→旧），带申请单号，可直接当对账依据看。 */
  listBudgetTransactions: (params: { budgetId?: string; limit?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.budgetId) query.set("budget_id", params.budgetId);
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    const suffix = query.toString() ? `?${query}` : "";
    return request<BudgetTransaction[]>(`/api/v1/budgets/transactions${suffix}`);
  },

  // ------------------------------------------------ 附件（M9）

  /** 某张申请的附件列表（新的在前）。 */
  listAttachments: (requestId: string) =>
    request<Attachment[]>(`/api/v1/requests/${requestId}/attachments`),

  /** 上传附件（走 XHR，带进度上报）。
   *
   * ============================ 三个必须这样做的地方 ============================
   * 1. **不要自己写 `Content-Type`**：multipart 的 `Content-Type` 里要带 boundary，
   *    而 boundary 是浏览器生成随机串时才知道的。`send()` 会为 `FormData`
   *    把默认的 `Content-Type: application/json` 删掉，XHR 那条路则是压根不设 ——
   *    传 `""` 是错的（浏览器会真的发一个空头，后端报 422 "file: Field required"）。
   * 2. **`File` 原样交给 FormData**：`filename` 由浏览器填，中文名会被正确编码。
   * 3. **走 XHR 而不是 `fetch`**：`fetch` 没有上传进度，进度条就无从谈起。
   *    见 `uploadWithProgress` 的说明。
   *
   * `progressToken` 可选：给了就沿途向 `onUploadProgress` 的订阅者报百分比。
   */
  uploadAttachment: (
    requestId: string,
    file: File,
    kind: AttachmentKind,
    progressToken?: string,
  ) => {
    const body = new FormData();
    body.append("file", file);
    body.append("kind", kind);
    if (progressToken) {
      return uploadWithProgress(
        `/api/v1/requests/${requestId}/attachments`,
        body,
        progressToken,
      );
    }
    return request<Attachment>(`/api/v1/requests/${requestId}/attachments`, {
      method: "POST",
      body,
    });
  },

  /** 删除附件（**软删除**：后端留审计痕迹，磁盘文件不删）。
   *
   * 204 返回空体 —— `request()` 已经处理了这种情况（返回 undefined）。
   */
  deleteAttachment: (attachmentId: string) =>
    request<void>(`/api/v1/attachments/${attachmentId}`, { method: "DELETE" }),

  /** 下载附件并触发浏览器保存。
   *
   * 为什么不用 `<a href="/api/v1/attachments/…">` 直接指过去：
   * 那样**拿不到错误**（403/404 会在新标签页里显示一段 JSON，
   * 用户只会看到一句"无权访问"而不知道发生了什么），也没法统一走
   * 客户端已有的 401 → 续期 → 重放逻辑。这里先取成 Blob，成功才落盘。
   */
  downloadAttachment: async (attachmentId: string, fallbackName: string) => {
    // 走 `sendWithRenewal`（注释里承诺的「401 → 续期 → 重放」）：
    // 上一版是裸 fetch，令牌 15 分钟过期后下载直接 401。
    const response = await sendWithRenewal(
      `/api/v1/attachments/${attachmentId}/download`,
      { credentials: "same-origin" },
    );
    if (!response.ok) {
      if (response.status === 401) handleSessionExpired();
      const body = (await response.json().catch(() => ({}))) as ApiErrorBody;
      throw new ApiError(
        body.error?.message ?? `下载失败：${response.status}`,
        response.status,
        body.error?.code,
        body.error?.request_id,
      );
    }
    const blob = await response.blob();
    const name =
      filenameFromDisposition(response.headers.get("Content-Disposition")) ?? fallbackName;

    const url = URL.createObjectURL(blob);
    try {
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      document.body.appendChild(link);
      link.click();
      link.remove();
    } finally {
      // 不释放就是内存泄漏：Blob URL 会一直把内容留在内存里直到页面关闭
      URL.revokeObjectURL(url);
    }
  },
};
