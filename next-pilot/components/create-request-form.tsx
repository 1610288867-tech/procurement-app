"use client";

/** 新建采购申请（与主线 frontend/src/pages/requester/RequestNew.tsx 同口径）：
 *  选品类 → 按 form_schema 渲染动态字段 → 明细行（界面「元」、提交「分」）。
 *  两步提交不是原子的：草稿建好、明细没写进去时明确告知并带到草稿页补明细。
 */

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";

import { errorMessageOf, sendWithRenewal } from "@/lib/auth-client";
import { formatFen, yuanToFen } from "@/lib/money";

type CategoryFormSchema = {
  properties?: Record<string, { type?: string; title?: string; format?: string }>;
  required?: string[];
};

/** 一行明细的界面态。金额用「元」文本存着，提交时才换算。 */
type LineRow = {
  name: string;
  spec: string;
  quantity: string;
  unit: string;
  unitPriceYuan: string;
};

const EMPTY_LINE: LineRow = { name: "", spec: "", quantity: "1", unit: "", unitPriceYuan: "" };

function schemaOf(formSchema: unknown): CategoryFormSchema {
  if (formSchema && typeof formSchema === "object") {
    return formSchema as CategoryFormSchema;
  }
  return {};
}

/** 按 form_schema 渲染动态字段（只支持 string / number / date 三类，与主线同口径）。 */
function DynamicFields({
  schema,
  values,
  onChange,
}: {
  schema: CategoryFormSchema;
  values: Record<string, string>;
  onChange: (key: string, value: string) => void;
}) {
  const entries = Object.entries(schema.properties ?? {});
  const required = new Set(schema.required ?? []);
  if (entries.length === 0) {
    return <p className="muted">这个品类没有配置动态表单字段，直接填明细即可。</p>;
  }
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
      {entries.map(([key, field]) => (
        <label key={key}>
          {field.title ?? key}
          {required.has(key) && <span className="muted">（必填）</span>}
          <input
            type={field.format === "date" ? "date" : field.type === "number" ? "number" : "text"}
            value={values[key] ?? ""}
            onChange={(event) => onChange(key, event.target.value)}
            required={required.has(key)}
            style={{ width: "100%" }}
          />
        </label>
      ))}
    </div>
  );
}

export function CreateRequestForm({
  categories,
  hasNoDepartment,
}: {
  categories: { id: string; name: string }[];
  hasNoDepartment: boolean;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [categoryId, setCategoryId] = useState("");
  const [title, setTitle] = useState("");
  const [reason, setReason] = useState("");
  const [formValues, setFormValues] = useState<Record<string, string>>({});
  const [lines, setLines] = useState<LineRow[]>([{ ...EMPTY_LINE }]);

  const selected = useMemo(
    () => categories.find((category) => category.id === categoryId),
    [categories, categoryId],
  );

  // 列表接口不带 form_schema（仅详情带）：选中品类后按需拉详情（401 走单飞续期）。
  const [schema, setSchema] = useState<CategoryFormSchema>({});
  useEffect(() => {
    let alive = true;
    setSchema({});
    if (!selected) return;
    sendWithRenewal("/api/v1/categories/" + selected.id)
      .then(async (res) => {
        if (!alive) return;
        if (!res.ok) return; // 拿不到详情就当没有动态字段，提交时后端仍会如实校验
        const body = (await res.json()) as { form_schema?: unknown };
        setSchema(schemaOf(body.form_schema));
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [selected]);

  /** 界面合计（分）只是给人看的；落库金额由后端按明细重算。未填完的行不参与合计。 */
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

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);

    if (hasNoDepartment) {
      setError("当前账号没有所属部门，无法创建采购申请（部门决定预算归属与审批链）。");
      setBusy(false);
      return;
    }

    let items: { name: string; spec: string | null; quantity: number; unit: string; unit_price_fen: number }[];
    try {
      items = lines.map((line, index) => {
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
    } catch (validationError) {
      setError((validationError as Error).message);
      setBusy(false);
      return;
    }
    if (items.length === 0) {
      setError("至少要有 1 行明细");
      setBusy(false);
      return;
    }

    try {
      // 两步不是原子的（与主线同口径）：草稿建好、明细没写进去时明确告知并带到草稿页补明细。
      const createdRes = await sendWithRenewal("/api/v1/requests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          category_id: categoryId,
          title: title.trim(),
          reason: reason.trim() || null,
          form_data: formValues,
        }),
      });
      if (!createdRes.ok) {
        setError(`创建失败（${createdRes.status}）：${await errorMessageOf(createdRes)}`);
        setBusy(false);
        return;
      }
      const created = (await createdRes.json()) as { id: string; code: string; version: number };

      const itemsRes = await sendWithRenewal(`/api/v1/requests/${created.id}/items`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: created.version, items }),
      });
      if (!itemsRes.ok) {
        setError(
          `草稿 ${created.code} 已保存，但明细没写进去（${itemsRes.status}）—— 已打开草稿，补上明细再提交。`,
        );
        router.push(`/requests/${created.id}`);
        router.refresh();
        return;
      }
      router.push(`/requests/${created.id}`);
      router.refresh();
    } catch {
      setError("创建失败：网络中断。");
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2>新建采购申请</h2>
      <p className="desc">
        品类决定要填哪些动态字段；金额由明细算出（后端重算），界面只给只读合计。
        保存后是草稿，在详情页确认明细再提交审批。
      </p>
      {hasNoDepartment && (
        <p className="error-box">
          当前账号没有所属部门，无法创建采购申请。部门决定这笔钱从哪条预算出、审批链找谁。
        </p>
      )}
      <form
        onSubmit={onSubmit}
        style={{ display: "grid", gap: 12, marginTop: 10, maxWidth: 560 }}
      >
        <label>
          采购品类
          <select
            name="category_id"
            required
            value={categoryId}
            onChange={(event) => {
              setCategoryId(event.target.value);
              setFormValues({}); // 换品类 = 换一套表单字段，旧填值不带过去
            }}
            style={{ width: "100%" }}
          >
            <option value="">请选择</option>
            {categories.map((category) => (
              <option key={category.id} value={category.id}>
                {category.name}
              </option>
            ))}
          </select>
        </label>

        <label>
          标题
          <input
            name="title"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            required
            maxLength={80}
            placeholder="例如：行政部 10 月办公用品"
            style={{ width: "100%" }}
          />
        </label>

        {selected && (
          <div>
            <p className="muted" style={{ marginBottom: 4 }}>品类要求的信息</p>
            <DynamicFields
              schema={schema}
              values={formValues}
              onChange={(key, value) => setFormValues((current) => ({ ...current, [key]: value }))}
            />
          </div>
        )}

        <label>
          事由
          <textarea
            name="reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            rows={3}
            style={{ width: "100%" }}
          />
        </label>

        <div>
          <p className="muted" style={{ marginBottom: 4 }}>明细（金额界面填「元」，落库「分」）</p>
          <table>
            <thead>
              <tr><th>名称</th><th>规格</th><th>数量</th><th>单位</th><th>单价（元）</th><th>小计</th><th></th></tr>
            </thead>
            <tbody>
              {lines.map((line, index) => {
                let subtotal = "";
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
                        <button
                          type="button"
                          className="linkbtn"
                          onClick={() => setLines((current) => current.filter((_, i) => i !== index))}
                        >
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
            <button type="button" className="linkbtn" onClick={() => setLines((current) => [...current, { ...EMPTY_LINE }])}>
              加一行
            </button>
            <span className="muted">合计（只读预览）：{formatFen(previewTotalFen)}</span>
          </div>
        </div>

        <button type="submit" disabled={busy}>{busy ? "创建中…" : "创建草稿并保存明细"}</button>
        {error && <p className="error-box">{error}</p>}
      </form>
    </section>
  );
}
