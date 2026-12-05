import { CreateRequestForm } from "@/components/create-request-form";
import { RenewOn401 } from "@/components/renew-on-401";
import { getAccount, serverGet } from "@/lib/api";
import type { CategoryOut } from "@/lib/generated/types.gen";

export const metadata = { title: "新建申请" };

export default async function RequestNewPage() {
  const account = await getAccount();
  const res = await serverGet<CategoryOut[]>("/api/v1/categories");
  if (res.unauthorized) {
    return (
      <section className="card">
        <h2>新建申请</h2>
        <RenewOn401 />
      </section>
    );
  }
  if (!res.ok) {
    return <div className="error-box">品类读取失败（{res.status}）：{res.error}</div>;
  }
  const categories = res.data.filter((c) => c.active);
  if (categories.length === 0) {
    return <p className="muted">当前没有可用品类。</p>;
  }
  return (
    <CreateRequestForm
      categories={categories.map((c) => ({ id: c.id, name: c.name }))}
      hasNoDepartment={account !== null && !account.department_id}
    />
  );
}
