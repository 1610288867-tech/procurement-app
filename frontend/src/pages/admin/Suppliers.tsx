/** 供应商管理：新增 + 停用（停用要填原因，业务规则要求留痕）。
 *
 * 公开的 /suppliers 只读；写操作都在 /admin 下，M3 起要求 ADMIN 角色。
 * 这一页刻意列出**含已停用**的全部供应商 —— 公开列表按规则藏起来的，
 * 管理端必须留有痕迹，否则"这家怎么不见了"没法排查。
 */

import { useState, type FormEvent } from "react";

import {
  useAdminSuppliers,
  useCreateSupplier,
  useDisableSupplier,
} from "../../api/hooks/useCatalog";
import { useConfirm, useToast } from "../../components/Feedback";
import { formatDate } from "../../lib/datetime";
import {
  Badge,
  Button,
  Card,
  Cell,
  EmptyState,
  ErrorNote,
  Field,
  Input,
  Loading,
  PageHeader,
  Row,
  StatusBadge,
  Table,
} from "../../components/ui";

export default function AdminSuppliers() {
  const suppliers = useAdminSuppliers();
  const createSupplier = useCreateSupplier();
  const disableSupplier = useDisableSupplier();

  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [expiry, setExpiry] = useState("");
  const [disableTarget, setDisableTarget] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const confirm = useConfirm();
  const toast = useToast();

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
        qualification_expires_at: expiry ? `${expiry}T00:00:00+08:00` : null,
      },
      {
        onSuccess: () => {
          setName("");
          setCode("");
          setExpiry("");
          toast.success("供应商已新增");
        },
      },
    );
  }

  async function handleDisable(id: string, supplierName: string) {
    const ok = await confirm({
      title: `停用「${supplierName}」？`,
      description: (
        <>
          <p>停用后它不会再出现在可选供应商里，新的询价也不会发给它。</p>
          <p className="text-muted">
            原因会写进审计。目前没有「重新启用」入口 —— 要恢复得走数据库或接口。
          </p>
        </>
      ),
      confirmLabel: "停用",
      danger: true,
    });
    if (!ok) return;
    disableSupplier.mutate(
      { id, reason: reason.trim() },
      {
        onSuccess: () => {
          setDisableTarget(null);
          setReason("");
          toast.success("供应商已停用");
        },
        onError: (error) => toast.error((error as Error).message),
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
      />

      <Card title="新增供应商">
        <form onSubmit={handleCreate} className="flex flex-wrap items-end gap-4">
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
          <Button type="submit" disabled={createSupplier.isPending}>
            {createSupplier.isPending ? "提交中…" : "新增"}
          </Button>
        </form>
        <ErrorNote error={createSupplier.error} />
      </Card>

      <Card title="供应商（含已停用）">
        {suppliers.isPending && <Loading />}
        <ErrorNote error={suppliers.error} />

        {suppliers.data && suppliers.data.length === 0 && (
          <EmptyState>还没有供应商。</EmptyState>
        )}

        {suppliers.data && suppliers.data.length > 0 && (
          <Table caption="供应商档案" sticky dense head={["编码", "名称", "资质到期", "状态", "操作"]}>
            {suppliers.data.map((supplier) => (
              <Row key={supplier.id} className="align-top">
                <Cell className="font-mono text-muted">{supplier.code}</Cell>
                <Cell>{supplier.name}</Cell>
                <Cell className="text-muted">
                  <span className="flex items-center gap-2">
                    {formatDate(supplier.qualification_expires_at) ?? "—"}
                    {expiryBadge(supplier.qualification_expires_at)}
                  </span>
                </Cell>
                <Cell>
                  <StatusBadge active={supplier.active} />
                </Cell>
                <Cell>
                  {!supplier.active && <span className="text-faint">—</span>}
                  {supplier.active && disableTarget !== supplier.id && (
                    <button
                      onClick={() => {
                        setDisableTarget(supplier.id);
                        setReason("");
                      }}
                      className="text-sm text-danger hover:underline"
                    >
                      停用
                    </button>
                  )}
                  {supplier.active && disableTarget === supplier.id && (
                    <div className="flex items-center gap-2">
                      <Input
                        autoFocus
                        aria-label={`停用「${supplier.name}」的原因`}
                        value={reason}
                        onChange={(event) => setReason(event.target.value)}
                        placeholder="停用原因（必填）"
                        maxLength={200}
                        className="w-40"
                      />
                      <Button
                        variant="danger"
                        className="px-2 py-1 text-xs"
                        disabled={reason.trim() === "" || disableSupplier.isPending}
                        onClick={() => void handleDisable(supplier.id, supplier.name)}
                      >
                        确认
                      </Button>
                      <button
                        onClick={() => setDisableTarget(null)}
                        className="text-xs text-muted hover:underline"
                      >
                        取消
                      </button>
                    </div>
                  )}
                </Cell>
              </Row>
            ))}
          </Table>
        )}
        <ErrorNote error={disableSupplier.error} />
      </Card>
    </>
  );
}
