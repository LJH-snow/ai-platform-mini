import { expect, test, type Page } from '@playwright/test'

const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const panel = (page: Page) => page.getByRole('article', { name: '任务详情' })

async function login(page: Page): Promise<Record<string, string>> {
  const registered = await page.request.post('/api/v1/auth/register', {
    data: {
      email: 'jobs-' + Date.now() + '@example.org',
      password: 'secret123',
      display_name: 'Tester',
    },
  })
  expect(registered.status()).toBe(201)
  const { api_key } = await registered.json()
  await page.goto('/')
  await page.getByLabel('用户 API Key').fill(api_key)
  await button(page, '保存并使用').click()
  await expect(page.getByRole('combobox', { name: '切换工作区' })).toHaveValue(/.+/)
  return { Authorization: 'Bearer ' + api_key }
}

async function enqueue(page: Page, message: string, correct = false): Promise<string> {
  await button(page, '对话工作台').click()
  await button(page, 'Agent Run 模式').click()
  if (correct) await page.getByRole('combobox', { name: '自动纠错' }).selectOption('2')
  await page.getByLabel('输入消息').fill(message)
  if (correct) {
    for (const width of [320, 768, 1280, 1500]) {
      await page.setViewportSize({ width, height: 980 })
      const background = await button(page, '后台运行').boundingBox()
      const foreground = await button(page, '运行 Agent').boundingBox()
      expect(
        background &&
          foreground &&
          (background.x + background.width + 4 <= foreground.x ||
            background.y + background.height + 4 <= foreground.y),
        'Distinct run actions at ' + width,
      ).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
        width,
      )
    }
  }
  const response = page.waitForResponse(
    (r) => r.url().endsWith('/api/v1/tasks') && r.request().method() === 'POST',
  )
  await button(page, '后台运行').click()
  const submitted = await response
  expect(submitted.status()).toBe(202)
  const body = await submitted.json()
  expect(body.status).toBe('queued')
  expect(body).not.toHaveProperty('input')
  expect(submitted.headers().location).toBe('/api/v1/tasks/' + body.id)
  await button(page, '查看任务').click()
  await expect(panel(page)).toContainText(body.id)
  return body.id
}

test('a detached Agent survives navigation and has a scoped replay', async ({ page }) => {
  await login(page)
  const picker = page.getByRole('combobox', { name: '切换工作区' })
  const first = await picker.inputValue()
  const id = await enqueue(page, '演示自动纠错', true)
  const answer = '已修正计算式，6 × 7 = 42。'
  await expect(panel(page)).toContainText(answer)
  await expect(panel(page)).toContainText('已纠错 1 次')
  await expect(panel(page)).toContainText('45')
  await button(page, '查看运行回放').click()
  await expect(page.getByText('自动纠错 1/2')).toBeVisible()
  await button(page, '← 返回').click()
  await expect(panel(page)).toContainText(id)
  await button(page, '工作空间').click()
  await page.getByPlaceholder('新工作空间名称').fill('Other jobs')
  await button(page, '创建工作空间').click()
  await expect(picker.locator('option:checked')).toHaveText('Other jobs (owner)')
  await button(page, '任务中心').click()
  await expect(page.getByText('还没有可查看的任务')).toBeVisible()
  await expect(page.getByText(answer)).toHaveCount(0)
  await picker.selectOption(first)
  await expect(panel(page)).toContainText(answer)
  await page.reload()
  await button(page, '任务中心').click()
  await expect(panel(page)).toContainText(id)
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('queued and running jobs can be cancelled without triggering a second execution', async ({
  page,
}) => {
  const headers = await login(page)
  const first = await enqueue(page, '演示后台任务')
  await expect(panel(page)).toContainText('执行中', { timeout: 4500 })
  const second = await enqueue(page, '等候中的任务')
  await expect(panel(page)).toContainText('排队中', { timeout: 2500 })
  const requests: string[] = []
  page.on('request', (req) => {
    if (req.url().endsWith('/cancel')) requests.push(req.url())
  })
  await button(page, '取消任务').click()
  await button(page, '继续执行').click()
  expect(requests).toHaveLength(0)
  await button(page, '取消任务').click()
  await button(page, '确认取消').click()
  await expect(panel(page)).toContainText('已取消')
  await page.getByRole('button', { name: new RegExp(first.slice(0, 8)) }).click()
  await button(page, '取消任务').click()
  await button(page, '确认取消').click()
  await expect(panel(page)).toContainText('已取消')
  expect(requests).toHaveLength(2)
  const tasks = await (await page.request.get('/api/v1/tasks', { headers })).json()
  expect(tasks.map((task: { id: string }) => task.id)).toEqual([second, first])
  expect(tasks.every((task: { status: string }) => task.status === 'cancelled')).toBe(true)
  expect(tasks[0].started_at).toBeNull()
  expect(tasks[1].started_at).toBeTruthy()
})

test('a background tool approval updates the original task after a reload', async ({ page }) => {
  await login(page)
  const id = await enqueue(page, '演示人工审批')
  await button(page, '查看审批').click()
  await expect(page.getByRole('article', { name: '审批详情' })).toContainText('sum([2, 3, 5])')
  await button(page, '批准执行').click()
  await button(page, '确认批准').click()
  await expect(page.getByRole('heading', { name: '恢复结果' })).toBeVisible()
  await page.reload()
  await button(page, '任务中心').click()
  await expect(panel(page)).toContainText(id)
  await expect(panel(page)).toContainText('已执行获批计算，结果为 10。')
  await expect(panel(page)).toContainText('第 2 步')
  await expect(panel(page)).not.toContainText('sum([')
})

test('Prompt Studio submits a background pair and reopens the saved report', async ({ page }) => {
  const headers = await login(page)
  const created = await page.request.post('/api/v1/agents', {
    headers,
    data: { name: 'Pair Test', model: 'mock-model', tool_names: ['calculator'] },
  })
  expect(created.status()).toBe(201)
  for (const content of ['You are the decision model. PRIVATE_ONE', 'PRIVATE_TWO']) {
    const version = await page.request.post('/api/v1/prompts/agent_protocol/versions', {
      headers,
      data: { content },
    })
    expect(version.status()).toBe(201)
  }
  await button(page, 'Prompt Studio').click()
  await page.getByRole('button', { name: /agent_protocol/ }).click()
  await button(page, '版本对比评测').click()
  await page.getByRole('combobox', { name: '评测 Agent' }).selectOption((await created.json()).id)
  await page.getByRole('combobox', { name: '基准版本' }).selectOption('1')
  await page.getByRole('combobox', { name: '候选版本' }).selectOption('2')
  await page.getByRole('radio', { name: '自定义' }).check()
  await page.getByLabel('用例 1 问题').fill('PRIVATE_CASE')
  await button(page, '后台对比').click()
  await button(page, '查看任务').click()
  await expect(panel(page)).toContainText('2 / 2')
  await button(page, '查看评测报告').click()
  await expect(page.getByRole('heading', { name: '逐题结果' })).toBeVisible()
  await expect(page.getByText('退步', { exact: true })).toBeVisible()
  await expect(page.getByText(/PRIVATE_CASE|PRIVATE_ONE|PRIVATE_TWO/)).toHaveCount(0)
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await button(page, 'Agent 运行').click()
  await expect(page.getByText('还没有可查看的任务')).toBeVisible()
})
