/** 采购品类与**审批规则编辑器**。
 *
 * 2026-12 改版：**列表优先** —— 新增/编辑收进标题右侧按钮打开的宽弹窗
 * （规则列表在弹窗内容区独立滚动，底部操作栏固定），页面默认先看数据。
 * 规则编辑器仍是"下拉选角色 + 填金额阈值 + 增删行"，由前端拼成策略 JSON ——
 * 刻意不上 JSON 编辑器。
 *
 * 两个必须守住的点：
 *   1. 界面填「元」，请求体发「分」。换算只走 `lib/money.ts`。
 *   2. 后端 422 的 message **原样显示**，而且就显示在弹窗里 ——
 *      语义校验会返回"规则引用了未知字段 'amount'……"这种带字段名的提示，
 *      那就是管理员唯一能自救的线索；弹窗因此**失败不自动关**。
 */

import { useEffect, useMemo, useState, type FormEvent } from "react";

import type {
  ApprovalPolicy,
  ApprovalRole,
  ApprovalStep,
  Category,
  PolicySimulation,
} from "../../api/client";
import {
  useAdminCategories,
  useCreateCategory,
  useSimulateApprovalPolicy,
  useUpdateApprovalPolicy,
} from "../../api/hooks/useCatalog";
import { fenToYuan, yuanToFen } from "../../lib/money";
import { useToast } from "../../components/Feedback";
import {
  Button,
  Card,
  Dialog,
  EmptyState,
  ErrorNote,
  Field,
  Input,
  ListToolbar,
  Loading,
  PageHeader,
  Select,
} from "../../components/ui";
import { Pagination } from "../../components/Pagination";

const ROLE_OPTIONS: { value: ApprovalRole; label: string }[] = [
  { value: "DEPT_MANAGER", label: "部门主管" },
  { value: "DEPT_HEAD", label: "部门负责人" },
  { value: "PROCUREMENT", label: "采购专员" },
  { value: "FINANCE", label: "财务" },
  { value: "GM", label: "总经理" },
];

const ROLE_LABEL: Record<string, string> = Object.fromEntries(
  ROLE_OPTIONS.map((option) => [option.value, option.label]),
);

type RuleRow = { role: ApprovalRole; thresholdYuan: string };

const DEFAULT_ROWS: RuleRow[] = [{ role: "DEPT_MANAGER", thresholdYuan: "0" }];

const PAGE_SIZE = 10;

const ISSUE_KIND_LABEL: Record<string, string> = {
  POLICY_INVALID: "策略非法",
  EMPTY_CHAIN: "空审批链",
  ROLE_DUPLICATED: "重复角色",
  STEP_UNREACHABLE: "步骤不可达",
  RULE_ERROR: "规则求值失败",
};

const CHANGE_KIND_LABEL: Record<string, string> = {
  ROLE_ADDED: "新增角色",
  ROLE_REMOVED: "删除角色",
  ROLE_ORDER_CHANGED: "顺序变化",
  ROLE_MODE_CHANGED: "审批方式变化",
  CONDITION_CHANGED: "条件变化",
};

/** 取一个品类的审批链，**并容忍策略是空对象**。
 *
 * 后端**允许**出现 `approval_policy = {}`："审批链不许为空"是**提交申请时**的
 * 校验（422），不是"品类落库时"的校验。实测踩到过：`steps.length` 直接抛
 * `TypeError` 让整棵 React 树卸载 —— 一个字段坏掉不该让整页消失。
 */
function policySteps(policy: ApprovalPolicy | null | undefined): ApprovalStep[] {
  const steps = policy?.steps;
  return Array.isArray(steps) ? steps : [];
}

/** 只认"每一级都是 SINGLE、amount_fen >= 阈值，且无加急级 / 框架合同跳级 /
 * 条款号"这种简单形状；否则返回 null，不让表单编辑。
 *
 * ⚠️ 看不懂就拒绝是刻意的：表单保存时固定写 `mode: "SINGLE"`、
 * `skip_when_framework_contract: false`，并丢弃 `urgency_extra_step` 与
 * `clause_key`。把会签、加急级、框架合同跳级或带条款号的策略放进表单，
 * 点"保存"就会把它们静默改成单人单级 —— 审批链少人少级还不报错。
 * 这类策略请用 API 或直接改库维护。
 */
function rowsFromPolicy(policy: ApprovalPolicy | null | undefined): RuleRow[] | null {
  if (policy?.skip_when_framework_contract) return null;
  if (policy?.urgency_extra_step) return null;
  const steps = policySteps(policy);
  const rows: RuleRow[] = [];
  for (const step of steps) {
    // 缺省 mode 与 SINGLE 同义（后端 `approval_engine` 的取值默认），
    // 所以只有显式写 ALL 才算“表单表达不了”。
    if (step.mode === "ALL") return null;
    if (step.clause_key) return null;
    const gte = (step.when as { gte?: unknown } | undefined)?.gte;
    if (
      !Array.isArray(gte) ||
      gte.length !== 2 ||
      gte[0] !== "amount_fen" ||
      typeof gte[1] !== "number"
    ) {
      return null;
    }
    rows.push({ role: step.role, thresholdYuan: fenToYuan(gte[1]) });
  }
  // 空 steps 是合法状态（刚建的品类还没有策略）—— 返回 [] 让表单能进去补第一级；
  // 只有"形状看不懂"才返回 null，避免把别人的规则覆盖掉。
  return Array.isArray(steps) ? rows : null;
}

function buildPolicy(rows: RuleRow[]): ApprovalPolicy {
  return {
    steps: rows.map((row, index) => ({
      order: (index + 1) * 10,
      role: row.role,
      mode: "SINGLE" as const,
      // 界面是「元」，这里换成「分」——全项目唯一允许做这个换算的地方
      when: { gte: ["amount_fen", yuanToFen(row.thresholdYuan)] },
    })),
    skip_when_framework_contract: false,
  };
}

export default function AdminCategories() {
  const categories = useAdminCategories();
  const createCategory = useCreateCategory();
  const updatePolicy = useUpdateApprovalPolicy();
  const simulatePolicy = useSimulateApprovalPolicy();
  const toast = useToast();

  const [dialogOpen, setDialogOpen] = useState(false);
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [rows, setRows] = useState<RuleRow[]>(DEFAULT_ROWS);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingVersion, setEditingVersion] = useState<number | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const [simulation, setSimulation] = useState<PolicySimulation | null>(null);
  // 2A.11（审查 #18，2026-12-22）：模拟通过**不自动发布** —— 先展示影响
  // （链变化/阻断），管理员点「确认发布」才真正写库。阻断存在时连确认按钮都不给。
  const [pendingPublish, setPendingPublish] = useState<{
    policy: ApprovalPolicy;
    simulation: PolicySimulation;
  } | null>(null);

  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);

  const mutation = editingId ? updatePolicy : createCategory;
  const submitting = mutation.isPending || simulatePolicy.isPending;

  // 任何规则编辑都会让上一次模拟失效；保存时永远重新请求最新数据库现行版。
  useEffect(() => {
    setSimulation(null);
    setPendingPublish(null);
  }, [rows, editingId]);

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    if (!keyword) return categories.data ?? [];
    return (categories.data ?? []).filter(
      (category) =>
        category.code.toLowerCase().includes(keyword) ||
        category.name.toLowerCase().includes(keyword),
    );
  }, [categories.data, search]);
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount);
  const pageRows = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  function changeSearch(next: string) {
    setSearch(next);
    setPage(1);
  }

  function openCreate() {
    setEditingId(null);
    setEditingVersion(null);
    setName("");
    setCode("");
    setRows(DEFAULT_ROWS);
    setLocalError(null);
    setSimulation(null);
    setPendingPublish(null);
    createCategory.reset();
    updatePolicy.reset();
    setDialogOpen(true);
  }

  function openEdit(category: Category) {
    const loaded = rowsFromPolicy(category.approval_policy);
    if (!loaded) {
      toast.error(
        `品类 ${category.code} 的审批策略不是表单能编辑的简单形状` +
          "（含会签、加急级、框架合同跳级、条款号或非金额阈值），" +
          "为避免静默改写审批链，请用 API 或直接改库维护。",
      );
      return;
    }
    setEditingId(category.id);
    setEditingVersion(category.version);
    setName(category.name);
    setCode(category.code);
    setRows(loaded);
    setLocalError(null);
    setSimulation(null);
    setPendingPublish(null);
    createCategory.reset();
    updatePolicy.reset();
    setDialogOpen(true);
  }

  function closeDialog() {
    if (mutation.isPending) return; // 提交中不允许误关
    setDialogOpen(false);
    setEditingId(null);
    setEditingVersion(null);
    setLocalError(null);
    setSimulation(null);
    setPendingPublish(null);
    createCategory.reset();
    updatePolicy.reset();
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLocalError(null);

    if (rows.length === 0) {
      setLocalError("至少要有一级审批：金额 ≥ 0 元，任何请求都命中。");
      return;
    }

    let policy: ApprovalPolicy;
    try {
      policy = buildPolicy(rows);
    } catch (error) {
      // yuanToFen 对非法金额抛错，而不是静默当 0 —— 静默把错误金额存进库更危险
      setLocalError((error as Error).message);
      return;
    }

    if (editingId) {
      if (editingVersion === null) {
        setLocalError("缺少品类版本；请关闭弹窗后重新打开再保存。");
        return;
      }
      simulatePolicy.mutate(
        { id: editingId, policy },
        {
          // 模拟失败（422 策略非法 / 500）也要说话：上一版只有 onSuccess，
          // 模拟一失败弹窗就原地不动，点「保存策略」毫无反应（2026-12-20 审查）。
          onError: (error) => setLocalError((error as Error).message),
          onSuccess: (result) => {
            setSimulation(result);
            const blockers = result.issues;
            if (blockers.length > 0) {
              setPendingPublish(null);
              setLocalError(`发现 ${blockers.length} 个发布阻断问题；保存已取消。`);
              return;
            }
            // 2A.11：模拟无阻断也**不直接发布** —— 停在"展示影响"这一步，
            // 由管理员看清新旧链变化后手动确认（原实现模拟过就静默写库）。
            setPendingPublish({ policy, simulation: result });
          },
        },
      );
    } else {
      createCategory.mutate(
        { name: name.trim(), code: code.trim(), approval_policy: policy },
        {
          onSuccess: () => {
            setDialogOpen(false);
            toast.success("品类已创建");
          },
        },
      );
    }
  }

  /** 2A.11：模拟通过后由管理员**手动确认**才发布（阻断时按钮不出现）。 */
  function publishPending() {
    if (!pendingPublish || editingId === null || editingVersion === null) return;
    updatePolicy.mutate(
      { id: editingId, policy: pendingPublish.policy, expectedVersion: editingVersion },
      {
        onSuccess: () => {
          setDialogOpen(false);
          setEditingId(null);
          setEditingVersion(null);
          setSimulation(null);
          setPendingPublish(null);
          toast.success("审批策略已保存");
        },
        // 失败不关弹窗：422/409 的原文留在弹窗里，编辑内容可就地修改
      },
    );
  }

  return (
    <>
      <PageHeader
        title="采购品类"
        description="审批层级按金额动态生成，规则存在品类上：改规则不改代码。"
        breadcrumb={[{ label: "首页", to: "/" }, { label: "管理员" }, { label: "采购品类" }]}
        action={<Button onClick={openCreate}>新增品类</Button>}
      />

      <Card title="采购品类">
        <ListToolbar
          searchValue={search}
          onSearchChange={changeSearch}
          searchPlaceholder="搜编码或名称"
          resultInfo={
            categories.isPending
              ? null
              : search.trim() === ""
                ? `共 ${filtered.length} 个品类`
                : `匹配 ${filtered.length} 个`
          }
        />

        {categories.isPending && <Loading label="读取品类…" />}
        <ErrorNote error={categories.error} />

        {categories.data && categories.data.length === 0 && (
          <EmptyState>还没有品类。点右上角「新增品类」创建第一个。</EmptyState>
        )}
        {categories.data && categories.data.length > 0 && filtered.length === 0 && (
          <EmptyState>没有匹配「{search.trim()}」的品类。换个词，或清空搜索看全部。</EmptyState>
        )}

        {pageRows.length > 0 && (
          <ul className="space-y-3">
            {pageRows.map((category) => {
              // 每个品类都先取一次（**不能**在 JSX 里直接 `.steps.length`，见 `policySteps`）
              const steps = policySteps(category.approval_policy);
              return (
                <li
                  key={category.id}
                  className="rounded-lg border border-line bg-white p-4 text-sm"
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="min-w-0">
                      <span className="font-mono text-muted">{category.code}</span>
                      <span className="mx-2 text-faint">|</span>
                      <span className="text-ink">{category.name}</span>
                      <span className="ml-2 text-xs text-muted">
                        版本 {category.version} · {steps.length} 级
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => openEdit(category)}
                      className="shrink-0 text-sm text-body hover:underline"
                    >
                      编辑策略
                    </button>
                  </div>
                  {steps.length === 0 ? (
                    // 空策略不是"0 级审批"，而是**这条链配置坏了**：
                    // 用它的品类提交申请会 422（`approval_chain_required`）。
                    <p className="mt-2 text-xs text-danger">
                      该品类没有配置审批策略 —— 用它提交申请会被拒绝（422）。
                      请点「编辑策略」补上第一级（金额 ≥ 0 元）。
                    </p>
                  ) : (
                    <ol className="mt-2 space-y-0.5 text-xs text-muted">
                      {steps.map((step) => {
                        const gte = (step.when as { gte?: unknown[] } | undefined)?.gte;
                        const threshold =
                          Array.isArray(gte) && typeof gte[1] === "number"
                            ? `${fenToYuan(gte[1])} 元`
                            : JSON.stringify(step.when);
                        return (
                          <li key={step.order}>
                            {step.order}. {ROLE_LABEL[step.role] ?? step.role} · 金额 ≥{" "}
                            {threshold} · {step.mode === "ALL" ? "会签" : "或签"}
                          </li>
                        );
                      })}
                    </ol>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {filtered.length > PAGE_SIZE && (
          <Pagination page={safePage} pageSize={PAGE_SIZE} total={filtered.length} onChange={setPage} />
        )}
      </Card>

      {/* ---- 新增 / 编辑弹窗（宽版：规则列表独立滚动）---- */}
      <Dialog
        open={dialogOpen}
        onOpenChange={(next) => {
          if (!next && mutation.isPending) return;
          if (!next) closeDialog();
        }}
        width="lg"
        title={editingId ? "修改审批策略" : "新增采购品类"}
        description="金额单位是「元」，提交时会转成「分」。第一级必须是 0 元（任何金额都要命中，否则某些金额区间会没有人审）。"
        footer={
          <>
            <Button variant="ghost" disabled={submitting} onClick={closeDialog}>
              取消
            </Button>
            <Button type="submit" form="admin-category-form" loading={mutation.isPending}>
              {submitting ? "提交中…" : editingId ? "保存策略" : "新增"}
            </Button>
          </>
        }
      >
        <form id="admin-category-form" onSubmit={handleSubmit} className="space-y-5">
          <div className="flex flex-wrap items-end gap-4">
            <Field label="名称">
              <Input
                value={name}
                onChange={(event) => setName(event.target.value)}
                required
                maxLength={200}
                disabled={editingId !== null}
              />
            </Field>
            <Field label="编码">
              <Input
                className="font-mono"
                value={code}
                onChange={(event) => setCode(event.target.value)}
                required
                maxLength={64}
                placeholder="CAT-OFFICE"
                disabled={editingId !== null}
              />
            </Field>
          </div>

          <div>
            <p className="text-sm font-medium text-body">审批规则</p>
            <div className="mt-3 max-h-64 space-y-2 overflow-y-auto pr-1">
              {rows.map((row, index) => (
                <div key={index} className="flex items-center gap-2">
                  <span className="w-6 text-right text-xs text-faint">{index + 1}</span>
                  <Select
                    value={row.role}
                    onChange={(event) =>
                      setRows(
                        rows.map((item, i) =>
                          i === index
                            ? { ...item, role: event.target.value as ApprovalRole }
                            : item,
                        ),
                      )
                    }
                  >
                    {ROLE_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </Select>
                  <span className="whitespace-nowrap text-sm text-muted">金额 ≥</span>
                  <Input
                    className="w-28 text-right"
                    value={row.thresholdYuan}
                    onChange={(event) =>
                      setRows(
                        rows.map((item, i) =>
                          i === index
                            ? { ...item, thresholdYuan: event.target.value }
                            : item,
                        ),
                      )
                    }
                  />
                  <span className="whitespace-nowrap text-sm text-muted">元</span>
                  <button
                    type="button"
                    disabled={rows.length === 1}
                    onClick={() => setRows(rows.filter((_, i) => i !== index))}
                    className="whitespace-nowrap text-xs text-muted hover:text-danger disabled:opacity-30"
                  >
                    删除
                  </button>
                </div>
              ))}
            </div>

            <button
              type="button"
              onClick={() => setRows([...rows, { role: "DEPT_HEAD", thresholdYuan: "1000" }])}
              className="mt-3 text-sm text-body hover:underline"
            >
              + 添加一级
            </button>
          </div>

          {editingId && (
            <section aria-label="发布前模拟">
              <div className="flex items-baseline justify-between gap-3">
                <p className="text-sm font-medium text-body">发布前模拟</p>
                {simulatePolicy.isPending && (
                  <span className="text-xs text-muted">正在模拟…</span>
                )}
              </div>
              {simulation ? (
                <div className="mt-2 rounded-md border border-line bg-section p-3 text-sm">
                  {simulation.issues.length === 0 ? (
                    <p className="text-success">未发现阻断问题，可以继续发布。</p>
                  ) : (
                    <div className="space-y-2">
                      <p className="font-medium text-danger">
                        发现 {simulation.issues.length} 个发布阻断问题
                      </p>
                      <ul className="space-y-1 text-xs">
                        {simulation.issues.map((issue, index) => (
                          <li key={`${issue.kind}-${issue.scenario_key ?? ""}-${index}`}>
                            {ISSUE_KIND_LABEL[issue.kind] ?? issue.kind}：
                            {issue.detail}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {simulation.changes.length > 0 && (
                    <ul className="mt-2 space-y-1 text-xs text-muted">
                      {simulation.changes.map((change, index) => (
                        <li key={`${change.kind}-${change.role}-${index}`}>
                          {CHANGE_KIND_LABEL[change.kind] ?? change.kind} ·{" "}
                          {ROLE_LABEL[change.role] ?? change.role} · {change.detail}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ) : (
                <p className="mt-2 text-xs text-muted">
                  保存前会用当前数据库版本模拟；修改规则后，旧结果立即失效。
                </p>
              )}
              {pendingPublish && (
                <div className="mt-3 flex flex-wrap items-center gap-3">
                  <Button
                    type="button"
                    disabled={updatePolicy.isPending}
                    onClick={publishPending}
                  >
                    {updatePolicy.isPending ? "发布中…" : "确认发布"}
                  </Button>
                  <span className="text-xs text-muted">
                    模拟通过后需要手动确认才会真正发布；修改任何规则都会要求重新模拟。
                  </span>
                </div>
              )}
            </section>
          )}

          {localError && (
            <p className="whitespace-pre-wrap rounded-sm border border-danger/30 bg-danger-bg px-3 py-2 text-sm text-danger">
              {localError}
            </p>
          )}
          {/* simulatePolicy.error 也要渲染：simulate 失败时 localError 已覆盖（onError），
              但 mutation（update/create）失败走这里；两个来源缺一个就会有"点了没反应"的死角。 */}
          <ErrorNote error={mutation.error ?? simulatePolicy.error} />
        </form>
      </Dialog>
    </>
  );
}
