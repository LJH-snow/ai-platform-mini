import { expect, test, type Page } from '@playwright/test'

const path = '/api/v1/benchmarks/prompt-comparisons'

async function openStudio(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Prompt Studio', exact: true }).click()
  await page.getByRole('button', { name: /agent_protocol/ }).click()
  await page.getByRole('button', { name: '版本对比评测' }).click()
}

test('compare two saved drafts, inspect a regression and reload the report', async ({ page }) => {
  const registered = await page.request.post('/api/v1/auth/register', {
    data: {
      email: `e2e-compare-${Date.now()}@example.test`,
      password: 'secret123',
      display_name: 'Reviewer',
    },
  })
  expect(registered.status()).toBe(201)
  const { api_key } = await registered.json()
  const headers = { Authorization: `Bearer ${api_key}` }
  const agent = await page.request.post('/api/v1/agents', {
    headers,
    data: { name: 'Release reviewer', model: 'mock-model', tool_names: ['calculator'] },
  })
  expect(agent.status()).toBe(201)
  const agentId = (await agent.json()).id
  // The mock provider recognizes "decision model" as an Agent protocol.
  // Without it the reply is plain text, invalid for an Agent decision.
  const versions = '/api/v1/prompts/agent_protocol/versions'
  for (const content of ['You are the decision model. SECRET_ONE', 'SECRET_TWO']) {
    const saved = await page.request.post(versions, { headers, data: { content } })
    expect(saved.status()).toBe(201)
  }
  const before = await (await page.request.get(versions, { headers })).json()

  await page.goto('/')
  await page.getByLabel('用户 API Key').fill(api_key)
  await page.getByRole('button', { name: '保存并使用' }).click()
  await openStudio(page)
  await page.getByRole('combobox', { name: '评测 Agent' }).selectOption(agentId)
  await page.getByRole('combobox', { name: '基准版本' }).selectOption('1')
  await page.getByRole('combobox', { name: '候选版本' }).selectOption('2')
  await page.getByRole('radio', { name: '自定义' }).check()
  await page.getByLabel('用例 1 问题').fill('PRIVATE_CASE')
  await page.getByLabel('用例 1 回答应包含').fill('Mock Provider')
  const submitted = page.waitForResponse(
    (reply) => reply.url().endsWith(path) && reply.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '运行对比' }).click()
  const response = await submitted
  expect(response.status()).toBe(201)
  const report = await response.json()
  expect(report.regression_count).toBe(1)
  expect(report.delta.pass_rate).toBe(-1)
  expect(JSON.stringify(report)).not.toMatch(/PRIVATE_CASE|SECRET_ONE|SECRET_TWO|Mock Provider/)
  const table = page.getByRole('table', { name: '指标对比' })
  await expect(table.getByRole('row', { name: /用例通过率/ })).toContainText('-100 个百分点')
  await expect(page.getByRole('heading', { name: '逐题结果' })).toBeVisible()
  const after = await (await page.request.get(versions, { headers })).json()
  expect(after).toEqual(before)

  await page.reload()
  await openStudio(page)
  await page.getByRole('combobox', { name: '评测历史' }).selectOption(String(report.id))
  await expect(page.getByRole('heading', { name: '对比结果' })).toBeVisible()
  await expect(page.getByText('退步', { exact: true })).toBeVisible()
  await expect(page.getByText('模型决策格式无效', { exact: true })).toBeVisible()
  await expect(table.getByRole('row', { name: /总 Token/ })).toContainText('15')
  await expect(page.getByText('PRIVATE_CASE')).toHaveCount(0)
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})
