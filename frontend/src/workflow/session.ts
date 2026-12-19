// Last workflow thread id, kept per user session so returning to the
// page restores the in-flight or completed task instead of losing it.
export const THREAD_STORAGE_KEY = 'ai-platform.workflow-thread'
// Last completed/terminal task thread id, kept across '新建任务' so the
// user can re-open a previous result without losing it.
export const LAST_THREAD_STORAGE_KEY = 'ai-platform.workflow-last-thread'

export function clearWorkflowSession(): void {
  sessionStorage.removeItem(THREAD_STORAGE_KEY)
  sessionStorage.removeItem(LAST_THREAD_STORAGE_KEY)
}
