import { expect, test, type Page } from '@playwright/test'

/** Register a fresh user through the auth UI and land in the console. */
async function register(page: Page, email: string): Promise<void> {
  await page.goto('/')
  await page.getByRole('button', { name: '登录 / 注册' }).click()
  await expect(page.getByRole('heading', { name: '登录' })).toBeVisible()
  await page.getByRole('button', { name: '注册' }).click()
  await expect(page.getByRole('heading', { name: '注册' })).toBeVisible()
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('显示名称').fill(email.split('@')[0])
  await page.getByLabel('密码').fill('secret123')
  await page.getByRole('button', { name: '注册', exact: true }).click()
  await expect(page.getByRole('button', { name: '对话工作台', exact: true })).toBeVisible({
    timeout: 30_000,
  })
}

test('create a new workspace via the workspace management page', async ({ page }) => {
  const email = `e2e-ws-create-${Date.now()}@test.com`
  await register(page, email)

  // Navigate to workspace management
  await page.getByRole('button', { name: '工作空间', exact: true }).click()

  // Create a new workspace
  await page.getByPlaceholder('新工作空间名称').fill('E2E Test Workspace')
  await page.getByRole('button', { name: '创建工作空间' }).click()

  // The new workspace should appear in the list
  await expect(page.getByRole('button', { name: /E2E Test Workspace/ })).toHaveAttribute(
    'aria-current',
    'true',
  )
  await expect(page.getByRole('cell', { name: email, exact: true })).toBeVisible()
  await expect(page.getByRole('table', { name: '我的 API Key 列表' })).toContainText(email)
  await expect.soft(page.getByRole('alert')).toHaveCount(0, { timeout: 2000 })
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 850 })
    const box = await page.getByPlaceholder('成员邮箱').boundingBox()
    expect.soft(box?.width).toBeGreaterThan(150)
    expect
      .soft(await page.evaluate(() => document.documentElement.scrollWidth))
      .toBeLessThanOrEqual(width)
  }
})

test('a removed member cannot switch back into the team', async ({ page }) => {
  const timestamp = Date.now()
  const member = await page.context().newPage()
  const email = `e2e-invite-member-${timestamp}@test.com`
  await register(member, email)
  await register(page, `e2e-invite-owner-${timestamp}@test.com`)
  const picker = member.getByRole('combobox', { name: '切换工作区' })
  const original = await picker.inputValue()
  const team = await page.getByRole('combobox', { name: '切换工作区' }).inputValue()

  await page.getByRole('button', { name: '工作空间', exact: true }).click()
  await page.getByPlaceholder('成员邮箱').fill(email)
  await page.getByLabel('角色', { exact: true }).selectOption('member')
  await page.getByRole('button', { name: '添加成员' }).click()
  const row = page.getByRole('row').filter({ hasText: email })
  await expect(row).toBeVisible()

  await member.reload()
  await picker.selectOption(team)
  await expect(picker).toHaveValue(team)
  await picker.selectOption(original)
  await expect(picker).toHaveValue(original)
  page.once('dialog', (dialog) => dialog.accept())
  await row.getByRole('button', { name: '移除' }).click()
  await expect(page.getByText(`已移除 ${email}`)).toBeVisible()

  await picker.selectOption(team)
  await expect(member.getByText(/切换工作空间失败/)).toBeVisible()
  await expect(picker).toHaveValue(original)
})

test('switching workspaces isolates agents and clears the previous editor', async ({ page }) => {
  await register(page, `e2e-switch-${Date.now()}@test.com`)
  const picker = page.getByRole('combobox', { name: '切换工作区' })
  await expect(picker).toHaveValue(/.+/)
  const first = await picker.inputValue()
  await page.getByRole('button', { name: '工作空间', exact: true }).click()
  await page.getByPlaceholder('新工作空间名称').fill('Switch test')
  await page.getByRole('button', { name: '创建工作空间' }).click()
  await expect(picker.locator('option:checked')).toHaveText('Switch test (owner)')
  const second = await picker.inputValue()
  expect(second).not.toBe(first)

  await page.getByRole('button', { name: 'Agent Studio', exact: true }).click()
  await page.getByLabel('名称', { exact: true }).fill('Team B bot')
  await page.getByPlaceholder('如 qwen3:4b').fill('mock')
  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/agents') && response.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '创建', exact: true }).click()
  const response = await saved
  expect(response.status()).toBe(201)
  expect((await response.json()).workspace_id).toBe(second)
  await page.getByRole('button', { name: /Team B bot/ }).click()
  await expect(page.getByLabel('名称', { exact: true })).toHaveValue('Team B bot')

  await picker.selectOption(first)
  await expect(page.getByText('暂无 Agent。')).toBeVisible()
  await expect(page.getByLabel('名称', { exact: true })).toHaveValue('')
  await expect(page.getByText('Team B bot')).toHaveCount(0)
  await picker.selectOption(second)
  await expect(page.getByRole('button', { name: /Team B bot/ })).toBeVisible()
  await page.reload()
  await expect(picker).toHaveValue(second)
  const signedOut = page.waitForResponse((reply) => reply.url().endsWith('/api/v1/auth/logout'))
  await page.getByRole('button', { name: '退出登录' }).click()
  expect((await signedOut).status()).toBe(200)
  await expect(picker).toHaveCount(0)
  await page.reload()
  await expect(page.getByText('需要 API Key', { exact: true })).toBeVisible()
  await expect(picker).toHaveCount(0)
})
