import { expect, test, type Page } from '@playwright/test'

async function openPending(page: Page): Promise<void> {
  await page.goto('/')
  await page.getByRole('button', { name: '登录 / 注册' }).click()
  await page.getByRole('button', { name: '注册' }).click()
  await page.getByLabel('邮箱').fill(`e2e-approval-${Date.now()}@example.org`)
  await page.getByLabel('显示名称').fill('Review')
  await page.getByLabel('密码').fill('secret123')
  await page.getByRole('button', { name: '注册', exact: true }).click()
  await page.getByRole('button', { name: '对话工作台', exact: true }).click()
  await page.getByRole('button', { name: 'Agent Run 模式' }).click()
  await page.getByLabel('输入消息').fill('演示人工审批')
  await page.getByRole('button', { name: '运行 Agent' }).click()
  await page.getByRole('button', { name: '查看审批' }).click()
  await expect(page.getByRole('heading', { name: '审批中心' })).toBeVisible()
  const detail = page.getByRole('article', { name: '审批详情' })
  await expect(detail).toContainText('code_executor')
  await expect(detail).toContainText('sum([2, 3, 5])')
}

test('approve a paused SSE run once, then review its history and answer', async ({ page }) => {
  await openPending(page)
  await page.getByLabel('审批意见（选填）').fill('已核对计算范围')
  const requests: string[] = []
  page.on('request', (request) => {
    if (request.url().endsWith('/approve')) requests.push(request.url())
  })
  await page.getByRole('button', { name: '批准执行' }).click()
  expect(requests).toHaveLength(0)
  await page.getByRole('button', { name: '确认批准' }).click()
  const answer = '已执行获批计算，结果为 10。'
  await expect(page.getByRole('heading', { name: '恢复结果' })).toBeVisible()
  await expect(page.getByText(answer, { exact: true })).toBeVisible()
  expect(requests).toHaveLength(1)
  await expect(page.getByRole('button', { name: '批准执行' })).toHaveCount(0)
  await page.getByRole('button', { name: '对话工作台', exact: true }).click()
  await expect(page.getByText(answer, { exact: true }).first()).toBeVisible()
  await page.reload()
  await page.getByRole('button', { name: '审批中心', exact: true }).click()
  await page.getByRole('button', { name: '审批历史' }).click()
  await expect(page.getByText('已核对计算范围')).toBeVisible()
  await expect(page.getByText(answer, { exact: true })).toBeVisible()
  await expect(page.getByText(/sum\(\[/)).toHaveCount(0)
  expect(requests).toHaveLength(1)
})

test('reject from a refreshed inbox without performing the tool call', async ({ page }) => {
  await openPending(page)
  await page.reload()
  await page.getByRole('button', { name: '审批中心', exact: true }).click()
  await page.getByRole('button', { name: '拒绝请求' }).click()
  await page.getByRole('button', { name: '确认拒绝' }).click()
  await expect(page.getByText(/请求已拒绝/)).toBeVisible()
  await expect(page.getByRole('heading', { name: '恢复结果' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '批准执行' })).toHaveCount(0)
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})
