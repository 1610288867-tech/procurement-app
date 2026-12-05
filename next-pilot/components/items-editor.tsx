"use client";

/** 草稿明细编辑（写操作垂直切片的「保存明细」一步）。
 *  整表替换 PUT /requests/{id}/items（version 乐观锁）；金额界面「元」→提交「分」。
 *  保存成功后 router.refresh() 让 RSC 重算金额并拿到新 version。
 */

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";

import type { ItemOut } from "@/lib/generated/types.gen";
import { errorMessageOf, sendWithRenewal } from "@/lib/auth-client";
import { fenToYuan, formatFen, yuanToFen } from "@/lib/money";

type LineRow = {
  name: string;
  spec: string;
  quantity: string;
  unit: string;
  unitPriceYuan: string;
};

function initialLines(items: ItemOut[]): LineRow[] {
  if (items.length === 0) return [{ name: "", spec: "", quantity: "1", unit: "", unitPriceYuan: "" }];
  return items.map((item) => ({
    name: item.name,
    spec: item.spec ?? "",
    quantity: String(item.quantity),
    unit: item.unit ?? "",
    unitPriceYuan: fenToYuan(item.unit_price_fen),
  }));
}

export function ItemsEditor({
  requestId,
  version,
  initialItems,
}: {
  requestId: string;
  version: number;
  initialItems: ItemOut[];
}) {
  const router = useRouter();
  const [lines, setLines] = useState<LineRow[]>(() => initialLines(initialItems));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const previewTotalFen = useMemo(() => {
    let total = 0;
    for (const line of lines) {
      try {
        const quantity = Number(line.quantity || "0");
        total += Math.round((Number.isFinite(quantity) ? quantity : 0) * yuanToFen(line.unitPriceYuan || "0"));
      } catch {
        return total;
      }
    }
    return total;
  }, [lines]);

  function updateLine(index: number, patch: Partial<LineRow>) {
    setLines((current) => current.map((line, i) => (i === index ? { ...line, ...patch } : line)));
  }

  async function onSave() {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const items = lines.map((line, index) => {
        const quantity = Number(line.quantity);
        if (!Number.isInteger(quantity) || quantity < 1) {
          throw new Error(`第 ${index + 1} 行：数量必须是 ≥ 1 的整数`);
        }
        const unit = line.unit.trim();
        if (!unit) {
          throw new Error(`第 ${index + 1} 行：单位不能为空`);
        }
        return {
          name: line.name.trim(),
          spec: line.spec.trim() || null,
          quantity,
          unit,
          unit_price_fen: yuanToFen(line.unitPriceYuan),
        };
      });
      const res = await sendWithRenewal(`/api/v1/requests/${requestId}/items`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version, items }),
      });
      if (res.ok) {
        setMessage("明细已保存（金额由后端重算）。");
        router.refresh(); // RSC 重算金额并带回新 version
      } else {
        setError(`保存失败（${res.status}）：${await errorMessageOf(res)}`);
      }
    } catch (validationError) {
      if (validationError instanceof Error && validationError.message.includes("行")) {
        setError(validationError.message); // 本地行校验错误
      } else {
        setError("保存失败：网络中断。");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2>明细编辑（草稿）</h2>
      <p className="desc">整表替换保存（version 乐观锁）；小计与合计只是预览，落库金额由后端按明细重算。</p>
      <table>
        <thead>
          <tr><th>名称</th><th>规格</th><th>数量</th><th>单位</th><th>单价（元）</th><th>小计</th><th></th></tr>
        </thead>
        <tbody>
          {lines.map((line, index) => {
            let subtotal = "—";
            try {
              const quantity = Number(line.quantity || "0");
              if (Number.isFinite(quantity) && line.unitPriceYuan !== "") {
                subtotal = formatFen(Math.round(quantity * yuanToFen(line.unitPriceYuan)));
              }
            } catch {
              subtotal = "—";
            }
            return (
              <tr key={index}>
                <td><input value={line.name} onChange={(e) => updateLine(index, { name: e.target.value })} style={{ width: 140 }} /></td>
                <td><input value={line.spec} onChange={(e) => updateLine(index, { spec: e.target.value })} style={{ width: 90 }} /></td>
                <td><input value={line.quantity} onChange={(e) => updateLine(index, { quantity: e.target.value })} style={{ width: 56 }} /></td>
                <td><input value={line.unit} onChange={(e) => updateLine(index, { unit: e.target.value })} style={{ width: 56 }} /></td>
                <td><input value={line.unitPriceYuan} onChange={(e) => updateLine(index, { unitPriceYuan: e.target.value })} style={{ width: 90 }} /></td>
                <td className="muted">{subtotal}</td>
                <td>
                  {lines.length > 1 && (
                    <button type="button" className="linkbtn" onClick={() => setLines((current) => current.filter((_, i) => i !== index))}>
                      删行
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="row" style={{ justifyContent: "flex-start", gap: 12, marginTop: 6 }}>
        <button type="button" className="linkbtn" onClick={() => setLines((current) => [...current, { name: "", spec: "", quantity: "1", unit: "", unitPriceYuan: "" }])}>
          加一行
        </button>
        <span className="muted">合计（只读预览）：{formatFen(previewTotalFen)}</span>
        <button onClick={onSave} disabled={busy}>
          {busy ? "保存中…" : "保存明细"}
        </button>
      </div>
      {message && <p className="muted" style={{ marginTop: 6 }}>{message}</p>}
      {error && <p className="error-box" style={{ marginTop: 6 }}>{error}</p>}
    </section>
  );
}
