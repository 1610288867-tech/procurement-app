/** 渲染兜底：页面里任何一处渲染期异常，都不该让整页变成白屏。
 *
 * 改之前没有 ErrorBoundary：只要某个组件在 render 阶段抛一次错
 * （例如后端返回了一个前端没料到的值），React 会卸载整棵树 —— 用户看到的是空白页，
 * 控制台之外没有任何线索，也没有"再试一次"的入口。
 *
 * 这里只做三件事：说清楚"是哪一块坏了"、给一个重试（重新渲染）、给一个回首页。
 * 不做错误上报 —— 这个项目没有上报后端，假装有会误导后来的人。
 */

import { Component, type ErrorInfo, type ReactNode } from "react";

type Props = { children: ReactNode };
type State = { error: Error | null };

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 保留控制台线索：没有它，这个兜底只会把问题藏起来。
    console.error("页面渲染失败", error, info.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;

    return (
      <div className="mx-auto max-w-2xl rounded-lg border border-line bg-card p-6 shadow-card">
        <h1 className="text-lg font-semibold text-ink">这一页没能画出来</h1>
        <p className="mt-2 text-sm text-body">
          页面在渲染时遇到了一个异常。你填的内容没有提交，刷新后可以重来。
        </p>
        <pre className="mt-4 max-h-40 overflow-auto rounded-md bg-section p-3 text-xs text-muted">
          {this.state.error.message}
        </pre>
        <div className="mt-5 flex flex-wrap items-center gap-3">
          <button
            type="button"
            onClick={() => this.setState({ error: null })}
            className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-fg transition-colors hover:bg-primary-hover"
          >
            再试一次
          </button>
          <a href="/" className="text-sm text-body hover:underline">
            回到工作台
          </a>
        </div>
      </div>
    );
  }
}
