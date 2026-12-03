/** 预算：部门 × 年度 × 品类。
 *
 * 界面填「元」，请求体发「分」，库里存「分」——换算只走 `lib/money.ts`。
 *
 * 2026-12 改版：新增收进标题右侧按钮的弹窗（表单字段与主数据提示都搬进去，
 * 失败不关弹窗）；列表加搜索（部门 / 品类 / 年度）与每页 10 条的前端分页。
 * **行内改总额保留**：它是"只改一个数"的轻编辑，带乐观锁（version 原样回传，
 * 别人先改过返回 409），不适合塞进弹窗。
 */

import { Fragment, useMemo, useState, type FormEvent } from "react";

import type { Budget } from "../../api/client";
import {
  useAdminCategories,
  useBudgets,
  useCreateBudget,
  useDepartments,
  useUpdateBudget,
} from "../../api/hooks/useCatalog";
import { fenToYuan, formatFen, yuanToFen } from "../../lib/money";
import { useToast } from "../../components/Feedback";
import {
  Button,
  Card,
  Cell,
  Dialog,
  EmptyState,
  ErrorNote,
  Field,
  HintNote,
  Input,
  ListToolbar,
  Loading,
  PageHeader,
  Row,
  Select,
  Table,
} from "../../components/ui";
import { Pagination } from "../../components/Pagination";

const PAGE_SIZE = 10;

/** 表头与行内编辑的 `colSpan` **共用这一个数组**：加一列时不会忘掉那个数字。 */
const BUDGET_HEAD = [
  "部门",
  "品类",
  "年度",
  <span className="block text-right">总额</span>,
  <span className="block text-right">已预留</span>,
  <span className="block text-right">已花</span>,
  <span className="block text-right">可用</span>,
  <span className="block text-right">操作</span>,
];

export default function AdminBudgets() {
  const departments = useDepartments();
  const categories = useAdminCategories();
  const budgets = useBudgets();
  const createBudget = useCreateBudget();
  const updateBudget = useUpdateBudget();
  const toast = useToast();

  const [createOpen, setCreateOpen] = useState(false);
  const [departmentId, setDepartmentId] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [year, setYear] = useState(String(new Date().getFullYear()));
  const [amountYuan, setAmountYuan] = useState("1000");
  const [localError, setLocalError] = useState<string | null>(null);

  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);

  // 改总额是**行内**编辑：一次只开一行，`version` 从那一行读出来原样回传。
  const [editing, setEditing] = useState<{
    id: string;
    version: number;
    amount: string;
  } | null>(null);
  const [editError, setEditError] = useState<string | null>(null);

  const departmentName = new Map(
    (departments.data ?? []).map((item) => [item.id, item.name]),
  );
  const categoryName = new Map(
    (categories.data ?? []).map((item) => [item.id, item.name]),
  );

  const masterPending = departments.isPending || categories.isPending;
  const masterError = departments.error ?? categories.error;
  const masterEmpty =
    !masterPending &&
    !masterError &&
    ((departments.data?.length ?? 0) === 0 || (categories.data?.length ?? 0) === 0);

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    if (!keyword) return budgets.data ?? [];
    return (budgets.data ?? []).filter((budget) => {
      const department = departmentName.get(budget.department_id) ?? "";
      const category = categoryName.get(budget.category_id) ?? "";
      return (
        department.toLowerCase().includes(keyword) ||
        category.toLowerCase().includes(keyword) ||
        String(budget.year).includes(keyword)
      );
    });
  }, [budgets.data, search, departmentName, categoryName]);
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount);
  const pageRows = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  function changeSearch(next: string) {
    setSearch(next);
    setPage(1);
  }

  function openCreate() {
    setDepartmentId("");
    setCategoryId("");
    setLocalError(null);
    createBudget.reset();
    setCreateOpen(true);
  }

  function closeCreate() {
    if (createBudget.isPending) return; // 提交中不允许误关
    setCreateOpen(false);
    setLocalError(null);
    createBudget.reset();
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLocalError(null);

    let amountFen: number;
    try {
      // 界面是「元」，这里换成「分」——全项目唯一允许做这个换算的地方
      amountFen = yuanToFen(amountYuan);
    } catch (error) {
      setLocalError((error as Error).message);
      return;
    }

    createBudget.mutate(
      {
        department_id: departmentId,
        category_id: categoryId,
        year: Number(year),
        amount_fen: amountFen,
      },
      {
        onSuccess: () => {
          setCreateOpen(false);
          setAmountYuan("1000");
          toast.success("预算已保存");
        },
        // 失败（主数据缺失 / 唯一约束）留在弹窗里，改完就地重提
      },
    );
  }

  function startEdit(budget: Budget) {
    setEditError(null);
    setEditing({
      id: budget.id,
      version: budget.version,
      amount: fenToYuan(budget.amount_total_fen),
    });
  }

  function cancelEdit() {
    setEditing(null);
    setEditError(null);
  }

  function saveEdit(budget: Budget, event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setEditError(null);
    if (!editing) return;

    let amountFen: number;
    try {
      amountFen = yuanToFen(editing.amount);
    } catch (error) {
      setEditError((error as Error).message);
      return;
    }

    updateBudget.mutate(
      { id: budget.id, amountFen, expectedVersion: editing.version },
      {
        onSuccess: (updated) => {
          setEditing(null);
          toast.success(`预算总额已改为 ${formatFen(updated.amount_total_fen)}`);
        },
        onError: (error) => {
          // 409 = 别人先改过；422 = 低于「已预留 + 已花」。两种都显示后端原话。
          setEditError((error as Error).message);
        },
      },
    );
  }

  return (
    <>
      <PageHeader
        title="预算配置"
        description="部门 × 年度 × 品类；金额界面显示「元」，库里存「分」。"
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "系统管理" },
          { label: "预算配置" },
        ]}
        action={
          <Button onClick={openCreate} disabled={masterPending || !!masterError || masterEmpty}>
            新增预算
          </Button>
        }
      />

      <Card title="预算列表">
        <ListToolbar
          searchValue={search}
          onSearchChange={changeSearch}
          searchPlaceholder="搜部门 / 品类 / 年度"
          resultInfo={
            budgets.isPending
              ? null
              : search.trim() === ""
                ? `共 ${filtered.length} 条`
                : `匹配 ${filtered.length} 条`
          }
        />

        {budgets.isPending && <Loading label="读取预算…" />}
        <ErrorNote error={budgets.error} />

        {budgets.data && budgets.data.length === 0 && (
          <EmptyState>
            还没有预算。
            {masterEmpty ? "先要有部门和采购品类，才能配预算。" : "点右上角「新增预算」创建第一条。"}
          </EmptyState>
        )}
        {budgets.data && budgets.data.length > 0 && filtered.length === 0 && (
          <EmptyState>没有匹配「{search.trim()}」的预算。换个词，或清空搜索看全部。</EmptyState>
        )}

        {pageRows.length > 0 && (
          <>
            <Table caption="预算列表" sticky dense head={BUDGET_HEAD}>
              {pageRows.map((budget) => {
                const available =
                  budget.amount_total_fen -
                  budget.amount_reserved_fen -
                  budget.amount_spent_fen;
                const floorFen =
                  budget.amount_reserved_fen + budget.amount_spent_fen;
                return (
                  <Fragment key={budget.id}>
                    <Row>
                      <Cell>{departmentName.get(budget.department_id) ?? "—"}</Cell>
                      <Cell>{categoryName.get(budget.category_id) ?? "—"}</Cell>
                      <Cell className="text-muted">{budget.year}</Cell>
                      <Cell className="text-right font-mono">
                        {formatFen(budget.amount_total_fen)}
                      </Cell>
                      <Cell className="text-right font-mono text-muted">
                        {formatFen(budget.amount_reserved_fen)}
                      </Cell>
                      <Cell className="text-right font-mono text-muted">
                        {formatFen(budget.amount_spent_fen)}
                      </Cell>
                      <Cell
                        className={
                          "text-right font-mono " +
                          (available > 0 ? "text-success" : "text-danger")
                        }
                      >
                        <span title={`${fenToYuan(available)} 元`}>
                          {formatFen(available)}
                        </span>
                      </Cell>
                      <Cell className="text-right">
                        <Button
                          size="sm"
                          variant="ghost"
                          data-testid="budget-edit"
                          onClick={() => startEdit(budget)}
                        >
                          编辑
                        </Button>
                      </Cell>
                    </Row>

                    {editing?.id === budget.id && (
                      <Row>
                        <td colSpan={BUDGET_HEAD.length} className="bg-section/40 px-3 py-3">
                          <form
                            onSubmit={(event) => saveEdit(budget, event)}
                            className="flex flex-wrap items-end gap-3"
                          >
                            <Field
                              label="预算总额（元）"
                              hint={`不能低于「已预留 + 已花」：${formatFen(floorFen)}`}
                            >
                              <Input
                                data-testid="budget-edit-input"
                                className="w-32 text-right"
                                value={editing.amount}
                                onChange={(event) =>
                                  setEditing({ ...editing, amount: event.target.value })
                                }
                                required
                              />
                            </Field>
                            <Button
                              type="submit"
                              size="sm"
                              data-testid="budget-edit-save"
                              loading={updateBudget.isPending}
                            >
                              {updateBudget.isPending ? "保存中…" : "保存"}
                            </Button>
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              data-testid="budget-edit-cancel"
                              onClick={cancelEdit}
                            >
                              取消
                            </Button>
                          </form>
                          {editError && (
                            <p className="mt-2 text-sm text-danger">{editError}</p>
                          )}
                          <p className="mt-2 text-xs text-muted">
                            部门 / 年度 / 品类是这条预算的身份，不能改。保存会带上版本号：
                            别人先改过时返回 409，刷新后重试即可。
                          </p>
                        </td>
                      </Row>
                    )}
                  </Fragment>
                );
              })}
            </Table>
            <Pagination page={safePage} pageSize={PAGE_SIZE} total={filtered.length} onChange={setPage} />
          </>
        )}
      </Card>

      {/* ---- 新增预算弹窗 ---- */}
      <Dialog
        open={createOpen}
        onOpenChange={(next) => {
          if (!next && createBudget.isPending) return;
          if (!next) closeCreate();
          else openCreate();
        }}
        title="新增预算"
        description="部门 × 年度 × 品类 + 总额；金额按「元」填，系统换算成「分」存库。"
        footer={
          <>
            <Button variant="ghost" disabled={createBudget.isPending} onClick={closeCreate}>
              取消
            </Button>
            <Button type="submit" form="admin-budget-create" loading={createBudget.isPending}>
              {createBudget.isPending ? "提交中…" : "保存"}
            </Button>
          </>
        }
      >
        <form id="admin-budget-create" onSubmit={handleSubmit} className="space-y-4">
          {/* 三种"没有下拉项"的原因必须分开说：还在加载 / 接口失败 / 真的没配主数据。 */}
          {masterPending && <Loading label="读取部门与品类…" />}
          {masterError && <ErrorNote error={masterError} />}
          {masterEmpty && (
            <HintNote>先要有至少一个部门和采购品类，才能配预算。</HintNote>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="部门">
              <Select
                value={departmentId}
                onChange={(event) => setDepartmentId(event.target.value)}
                required
              >
                <option value="">请选择</option>
                {(departments.data ?? []).map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </Select>
            </Field>

            <Field label="品类">
              <Select
                value={categoryId}
                onChange={(event) => setCategoryId(event.target.value)}
                required
              >
                <option value="">请选择</option>
                {(categories.data ?? []).map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </Select>
            </Field>

            <Field label="年度">
              <Input
                className="w-full"
                type="number"
                min={2000}
                max={2100}
                value={year}
                onChange={(event) => setYear(event.target.value)}
                required
              />
            </Field>

            <Field label="预算金额（元）">
              <Input
                className="w-full text-right"
                value={amountYuan}
                onChange={(event) => setAmountYuan(event.target.value)}
                required
              />
            </Field>
          </div>

          {localError && (
            <p className="rounded-sm border border-danger/30 bg-danger-bg px-3 py-2 text-sm text-danger">
              {localError}
            </p>
          )}
          <ErrorNote error={createBudget.error} />
        </form>
      </Dialog>
    </>
  );
}
