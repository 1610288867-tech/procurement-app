/** 供应商管理：新增（弹窗）+ 停用（带原因的确认弹窗，业务规则要求留痕）。
 *
 * 公开的 /suppliers 只读；写操作都在 /admin 下，M3 起要求 ADMIN 角色。
 * 这一页刻意列出**含已停用**的全部供应商 —— 公开列表按规则藏起来的，
 * 管理端必须留有痕迹，否则"这家怎么不见了"没法排查。
 *
 * 2026-12 改版：**列表优先** —— 页面先看到数据，新增收进标题右侧按钮的弹窗；
 * 停用原因从表格行内输入框改成共享的 ReasonConfirmDialog（原来 8 列里塞
 * 输入框 + 两个按钮，把行高和布局都挤坏了）。搜索（编码/名称）+ 每页 10 条
 * 的前端分页；保存期间弹窗不关、后端 422 原样留在弹窗里。
 */

import { useMemo, useState, type FormEvent } from "react";

import {
  useAdminSuppliers,
  useCreateSupplier,
  useDisableSupplier,
} from "../../api/hooks/useCatalog";
import { formatDate } from "../../lib/datetime";
import {
  Badge,
  Button,
  Card,
  Cell,
  Dialog,
  EmptyState,
  ErrorNote,
  Field,
  Input,
  ListToolbar,
  PageHeader,
  ReasonConfirmDialog,
  Row,
  SkeletonTable,
  StatusBadge,
  Table,
} from "../../components/ui";
import { Pagination } from "../../components/Pagination";
import { useToast } from "../../components/Feedback";

const PAGE_SIZE = 10;

export default function AdminSuppliers() {
  const suppliers = useAdminSuppliers();
  const createSupplier = useCreateSupplier();
  const disableSupplier = useDisableSupplier();
  const toast = useToast();

  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [expiry, setExpiry] = useState("");

  // 停用：确认弹窗（原因必填），不再在表格行里塞输入框
  const [disableTarget, setDisableTarget] = useState<{ id: string; name: string } | null>(null);
  const [disableError, setDisableError] = useState<string | null>(null);

  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    if (!keyword) return suppliers.data ?? [];
    return (suppliers.data ?? []).filter(
      (supplier) =>
        supplier.code.toLowerCase().includes(keyword) ||
        supplier.name.toLowerCase().includes(keyword),
    );
  }, [suppliers.data, search]);
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount);
  const pageRows = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  function changeSearch(next: string) {
    setSearch(next);
    setPage(1);
  }

  /** 资质到期的提示：过期或 30 天内到期都要在列表里看得见。 */
  function expiryBadge(value: string | null | undefined) {
    if (!value) return null;
    const end = new Date(value).getTime();
    if (Number.isNaN(end)) return null;
    const days = Math.ceil((end - Date.now()) / 86_400_000);
    if (days < 0) return <Badge tone="danger">已过期</Badge>;
    if (days <= 30) return <Badge tone="warning">{days} 天后到期</Badge>;
    return null;
  }

  function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    createSupplier.mutate(
      {
        name: name.trim(),
        code: code.trim(),
        // 「资质有效期至 12-31」含 12-31 全天：按当天结束时刻发。
        // 旧写法是 +08:00 零点，资质的最后一天 0 点起就算"已过期"。
        qualification_expires_at: expiry ? `${expiry}T23:59:59+08:00` : null,
      },
      {
        onSuccess: () => {
          setCreateOpen(false);
          setName("");
          setCode("");
          setExpiry("");
          toast.success("供应商已新增");
        },
        // 失败不关弹窗：ErrorNote 在弹窗里，改完就地重提
      },
    );
  }

  function handleDisableConfirm(reason: string) {
    if (!disableTarget) return;
    setDisableError(null);
    disableSupplier.mutate(
      { id: disableTarget.id, reason },
      {
        onSuccess: () => {
          setDisableTarget(null);
          toast.success("供应商已停用");
        },
        onError: (error) => setDisableError((error as Error).message),
      },
    );
  }

  return (
    <>
      <PageHeader
        title="供应商管理"
        description="停用必须填原因（业务规则要求留痕）；已停用与资质过期的都会列在这里。"
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "管理员" },
          { label: "供应商管理" },
        ]}
        action={
          <Button onClick={() => setCreateOpen(true)}>新增供应商</Button>
        }
      />

      <Card title="供应商（含已停用）">
        <ListToolbar
          searchValue={search}
          onSearchChange={changeSearch}
          searchPlaceholder="搜编码或名称"
          resultInfo={
            suppliers.isPending
              ? null
              : search.trim() === ""
                ? `共 ${filtered.length} 家（含已停用）`
                : `匹配 ${filtered.length} 家`
          }
        />

        {suppliers.isPending && <SkeletonTable rows={5} />}
        <ErrorNote error={suppliers.error} />

        {suppliers.data && suppliers.data.length === 0 && (
          <EmptyState>还没有供应商。点右上角「新增供应商」加一个。</EmptyState>
        )}
        {suppliers.data && suppliers.data.length > 0 && filtered.length === 0 && (
          <EmptyState>没有匹配「{search.trim()}」的供应商。换个词，或清空搜索看全部。</EmptyState>
        )}

        {pageRows.length > 0 && (
          <>
            <Table caption="供应商档案" sticky dense head={["编码", "名称", "资质到期", "状态", "操作"]}>
              {pageRows.map((supplier) => (
                <Row key={supplier.id}>
                  <Cell className="whitespace-nowrap font-mono text-muted">{supplier.code}</Cell>
                  <Cell>{supplier.name}</Cell>
                  <Cell className="text-muted">
                    <span className="inline-flex items-center gap-2 whitespace-nowrap">
                      {formatDate(supplier.qualification_expires_at) ?? "—"}
                      {expiryBadge(supplier.qualification_expires_at)}
                    </span>
                  </Cell>
                  <Cell>
                    <StatusBadge active={supplier.active} />
                  </Cell>
                  <Cell className="text-right">
                    {supplier.active ? (
                      <button
                        type="button"
                        className="whitespace-nowrap text-sm text-danger hover:underline"
                        onClick={() => {
                          setDisableError(null);
                          setDisableTarget({ id: supplier.id, name: supplier.name });
                        }}
                      >
                        停用
                      </button>
                    ) : (
                      <span className="text-faint">—</span>
                    )}
                  </Cell>
                </Row>
              ))}
            </Table>
            <Pagination page={safePage} pageSize={PAGE_SIZE} total={filtered.length} onChange={setPage} />
          </>
        )}
      </Card>

      {/* ---- 新增供应商弹窗 ---- */}
      <Dialog
        open={createOpen}
        onOpenChange={(next) => {
          // 提交中不允许误关
          if (!next && createSupplier.isPending) return;
          setCreateOpen(next);
          if (!next) createSupplier.reset();
        }}
        title="新增供应商"
        description="编码是稳定标识；资质有效期留空 = 长期有效。"
        footer={
          <>
            <Button
              variant="ghost"
              disabled={createSupplier.isPending}
              onClick={() => setCreateOpen(false)}
            >
              取消
            </Button>
            <Button type="submit" form="admin-supplier-create" loading={createSupplier.isPending}>
              {createSupplier.isPending ? "提交中…" : "新增"}
            </Button>
          </>
        }
      >
        <form id="admin-supplier-create" onSubmit={handleCreate} className="space-y-4">
          <Field label="名称">
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              required
              maxLength={200}
            />
          </Field>
          <Field label="编码">
            <Input
              className="font-mono"
              value={code}
              onChange={(event) => setCode(event.target.value)}
              required
              maxLength={64}
              placeholder="SUP-001"
            />
          </Field>
          <Field label="资质有效期" hint="留空 = 长期有效">
            <Input
              type="date"
              value={expiry}
              onChange={(event) => setExpiry(event.target.value)}
            />
          </Field>
          <ErrorNote error={createSupplier.error} />
        </form>
      </Dialog>

      {/* ---- 停用确认弹窗（原因必填，写入审计）---- */}
      <ReasonConfirmDialog
        open={disableTarget !== null}
        onOpenChange={(next) => {
          if (!next && disableSupplier.isPending) return;
          setDisableTarget(null);
        }}
        title={disableTarget ? `停用「${disableTarget.name}」？` : "停用供应商"}
        description={
          <>
            <p>停用后它不会再出现在可选供应商里，新的询价也不会发给它。</p>
            <p className="text-muted">
              目前没有「重新启用」入口 —— 要恢复得走数据库或接口。
            </p>
          </>
        }
        confirmLabel="停用"
        pending={disableSupplier.isPending}
        error={disableError}
        onConfirm={handleDisableConfirm}
      />
    </>
  );
}
