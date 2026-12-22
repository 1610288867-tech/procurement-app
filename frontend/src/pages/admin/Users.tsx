/** 账号管理（审查添加项 2，2026-12-22；仅 ADMIN）。
 *
 * 列表 + 四个生命周期动作：停用/解冻、改姓名/角色/部门、重置口令。
 * 两条后端守卫在界面上也有对应提示：不能操作本人（409 SELF_ACCOUNT_ACTION）；
 * 停用与重置口令都会让该账号的旧令牌**当场失效**。
 * 所有写动作后端都写审计（审计日志页能看到）。
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../../api/client";
import type { AdminUserRow } from "../../api/client";
import { useMe } from "../../api/hooks/useAuth";
import { useConfirm, useToast } from "../../components/Feedback";
import {
  Badge,
  Button,
  Card,
  Cell,
  Dialog,
  ErrorNote,
  Field,
  Input,
  PageHeader,
  Row,
  Select,
  SkeletonTable,
  Table,
} from "../../components/ui";
import { formatDateTime } from "../../lib/datetime";

const ROLE_OPTIONS: { value: string; label: string }[] = [
  { value: "REQUESTER", label: "申请人" },
  { value: "DEPT_MANAGER", label: "部门主管" },
  { value: "DEPT_HEAD", label: "部门负责人" },
  { value: "PROCUREMENT", label: "采购" },
  { value: "FINANCE", label: "财务" },
  { value: "GM", label: "总经理" },
  { value: "RECEIVER", label: "收货" },
  { value: "ADMIN", label: "管理员" },
];

export default function Users() {
  const me = useMe();
  const toast = useToast();
  const confirm = useConfirm();
  const client = useQueryClient();

  const [q, setQ] = useState("");
  const [editTarget, setEditTarget] = useState<AdminUserRow | null>(null);
  const [editName, setEditName] = useState("");
  const [editRoles, setEditRoles] = useState<string[]>([]);
  const [editDepartmentId, setEditDepartmentId] = useState<string | null | undefined>(
    undefined,
  );
  const [resetTarget, setResetTarget] = useState<AdminUserRow | null>(null);
  const [newPassword, setNewPassword] = useState("");

  const users = useQuery({
    queryKey: ["admin", "users", q],
    queryFn: () => api.adminListUsers(q, 100),
  });
  const departments = useQuery({
    queryKey: ["departments"],
    queryFn: () => api.listDepartments(),
  });

  const invalidate = () => {
    void client.invalidateQueries({ queryKey: ["admin", "users"] });
  };

  const toggleActive = useMutation({
    mutationFn: ({ row }: { row: AdminUserRow }) =>
      row.active ? api.adminDisableUser(row.id) : api.adminEnableUser(row.id),
    onSuccess: (updated) => {
      invalidate();
      toast.success(updated.active ? "已解冻" : "已停用（旧令牌已失效）");
    },
    onError: (error) => toast.error((error as Error).message),
  });

  const update = useMutation({
    mutationFn: (body: {
      id: string;
      full_name?: string;
      roles?: string[];
      department_id?: string | null;
    }) =>
      api.adminUpdateUser(body.id, {
        ...(body.full_name !== undefined ? { full_name: body.full_name } : {}),
        ...(body.roles !== undefined ? { roles: body.roles } : {}),
        ...(body.department_id !== undefined ? { department_id: body.department_id } : {}),
      }),
    onSuccess: () => {
      invalidate();
      setEditTarget(null);
      toast.success("账号已更新（已写审计）");
    },
    onError: (error) => toast.error((error as Error).message),
  });

  const resetPassword = useMutation({
    mutationFn: ({ id, password }: { id: string; password: string }) =>
      api.adminResetUserPassword(id, password),
    onSuccess: () => {
      invalidate();
      setResetTarget(null);
      setNewPassword("");
      toast.success("口令已重置（该账号旧令牌已失效）");
    },
    onError: (error) => toast.error((error as Error).message),
  });

  async function onToggleActive(row: AdminUserRow) {
    const disabling = row.active;
    const ok = await confirm({
      title: disabling ? `停用 ${row.username}？` : `解冻 ${row.username}？`,
      description: (
        <p>
          {disabling
            ? "停用后该账号无法登录，已签发的登录态当场失效。"
            : "解冻后该账号可以重新登录。"}
        </p>
      ),
      confirmLabel: disabling ? "停用" : "解冻",
      danger: disabling,
    });
    if (!ok) return;
    toggleActive.mutate({ row });
  }

  function openEdit(row: AdminUserRow) {
    setEditName(row.full_name);
    setEditRoles(row.roles);
    setEditDepartmentId(undefined); // undefined = 未改动
    setEditTarget(row);
  }

  const rows = users.data?.items ?? [];

  return (
    <>
      <PageHeader
        title="账号管理"
        description="停用/解冻、改姓名/角色/部门、重置口令。所有动作写审计；不能对当前登录的账号本人执行。"
        breadcrumb={[
          { label: "首页", to: "/" },
          { label: "系统管理", to: "/" },
          { label: "账号管理" },
        ]}
      />

      <Card
        title="账号列表"
        description="按用户名或姓名搜索。停用不是删除：账号与其历史操作都保留。"
      >
        <div className="mb-3 max-w-sm">
          <Field label="搜索（用户名 / 姓名）">
            <Input
              value={q}
              onChange={(event) => setQ(event.target.value)}
              placeholder="例如 t16 或 张三"
            />
          </Field>
        </div>

        <ErrorNote error={users.error} />
        {users.isPending && <SkeletonTable />}
        {users.data && rows.length === 0 && (
          <p className="text-sm text-muted">没有匹配的账号。</p>
        )}

        {users.data && rows.length > 0 && (
          <Table
            caption="账号列表"
            sticky
            dense
            head={["用户名", "姓名", "部门", "角色", "状态", "创建时间", ""]}
          >
            {rows.map((row) => {
              const isSelf = me.data?.username === row.username;
              return (
                <Row key={row.id}>
                  <Cell className="font-mono text-xs">{row.username}</Cell>
                  <Cell>{row.full_name}</Cell>
                  <Cell>
                    {departments.data?.find((d) => d.id === row.department_id)?.name ??
                      "—"}
                  </Cell>
                  <Cell>
                    <span className="flex flex-wrap gap-1">
                      {row.roles.map((role) => (
                        <Badge key={role} tone="neutral">
                          {ROLE_OPTIONS.find((option) => option.value === role)?.label ??
                            role}
                        </Badge>
                      ))}
                    </span>
                  </Cell>
                  <Cell>
                    {row.active ? (
                      <Badge tone="success">启用</Badge>
                    ) : (
                      <Badge tone="neutral">已停用</Badge>
                    )}
                  </Cell>
                  <Cell className="whitespace-nowrap text-xs text-muted">
                    {formatDateTime(row.created_at)}
                  </Cell>
                  <Cell className="w-px whitespace-nowrap text-right">
                    <span className="flex justify-end gap-1.5">
                      <Button size="sm" variant="ghost" onClick={() => openEdit(row)}>
                        编辑
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={isSelf}
                        title={isSelf ? "不能对本人执行" : undefined}
                        onClick={() => void onToggleActive(row)}
                      >
                        {row.active ? "停用" : "解冻"}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={isSelf}
                        title={isSelf ? "不能对本人执行" : undefined}
                        onClick={() => {
                          setNewPassword("");
                          setResetTarget(row);
                        }}
                      >
                        重置口令
                      </Button>
                    </span>
                  </Cell>
                </Row>
              );
            })}
          </Table>
        )}
      </Card>

      {editTarget && (
        <Dialog
          open
          onOpenChange={(next) => {
            if (!next && update.isPending) return;
            setEditTarget(null);
          }}
          title={`编辑 ${editTarget.username}`}
          footer={
            <>
              <Button
                variant="ghost"
                disabled={update.isPending}
                onClick={() => setEditTarget(null)}
              >
                取消
              </Button>
              <Button
                loading={update.isPending}
                disabled={update.isPending || editRoles.length === 0}
                onClick={() =>
                  update.mutate({
                    id: editTarget.id,
                    full_name: editName.trim(),
                    roles: editRoles,
                    ...(editDepartmentId !== undefined
                      ? { department_id: editDepartmentId }
                      : {}),
                  })
                }
              >
                {update.isPending ? "保存中…" : "保存"}
              </Button>
            </>
          }
        >
          <Field label="姓名">
            <Input
              value={editName}
              onChange={(event) => setEditName(event.target.value)}
              maxLength={200}
            />
          </Field>
          <Field label="角色（至少一个；整体替换）">
            <div className="flex flex-wrap gap-2">
              {ROLE_OPTIONS.map((option) => (
                <label
                  key={option.value}
                  className="inline-flex items-center gap-1.5 text-sm text-body"
                >
                  <input
                    type="checkbox"
                    checked={editRoles.includes(option.value)}
                    onChange={(event) =>
                      setEditRoles((current) =>
                        event.target.checked
                          ? [...current, option.value]
                          : current.filter((role) => role !== option.value),
                      )
                    }
                  />
                  {option.label}
                </label>
              ))}
            </div>
          </Field>
          <Field label={"所属部门（改它会影响\u201c本部门可见\u201d的范围判定）"}>
            <Select
              value={editDepartmentId === undefined ? editTarget.department_id ?? "" : editDepartmentId ?? ""}
              onChange={(event) =>
                setEditDepartmentId(event.target.value || null)
              }
            >
              <option value="">（无部门 —— 系统级账号）</option>
              {(departments.data ?? []).map((department) => (
                <option key={department.id} value={department.id}>
                  {department.name}
                </option>
              ))}
            </Select>
          </Field>
          {update.isError && <ErrorNote error={update.error} />}
        </Dialog>
      )}

      {resetTarget && (
        <Dialog
          open
          onOpenChange={(next) => {
            if (!next && resetPassword.isPending) return;
            setResetTarget(null);
          }}
          title={`重置 ${resetTarget.username} 的口令？`}
          description={
            <p className="text-muted">
              新口令最少 8 位；重置后该账号已签发的登录态**当场失效**，
              需要用新口令重新登录。口令不会进审计。
            </p>
          }
          footer={
            <>
              <Button
                variant="ghost"
                disabled={resetPassword.isPending}
                onClick={() => setResetTarget(null)}
              >
                取消
              </Button>
              <Button
                loading={resetPassword.isPending}
                disabled={resetPassword.isPending || newPassword.length < 8}
                onClick={() =>
                  resetPassword.mutate({ id: resetTarget.id, password: newPassword })
                }
              >
                {resetPassword.isPending ? "重置中…" : "重置口令"}
              </Button>
            </>
          }
        >
          <Field label="新口令" hint="至少 8 位">
            <Input
              type="password"
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
              maxLength={128}
            />
          </Field>
          {resetPassword.isError && <ErrorNote error={resetPassword.error} />}
        </Dialog>
      )}

      {toggleActive.isError && <ErrorNote error={toggleActive.error} />}
    </>
  );
}
