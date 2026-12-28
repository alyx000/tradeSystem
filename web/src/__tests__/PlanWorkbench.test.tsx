import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import PlanWorkbench from '../pages/PlanWorkbench'
import { api } from '../lib/api'

vi.mock('../lib/api', () => ({
  api: {
    listPlanObservations: vi.fn(),
    updatePlanObservation: vi.fn(),
    listPlanDrafts: vi.fn(),
    listPlans: vi.fn(),
    createPlanDraft: vi.fn(),
    getPlanDraft: vi.fn(),
    updatePlanDraft: vi.fn(),
    confirmPlan: vi.fn(),
    getPlan: vi.fn(),
    updatePlan: vi.fn(),
    getPlanDiagnostics: vi.fn(),
    reviewPlan: vi.fn(),
  },
}))

function renderPage(date = '2026-04-10', qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/plans/${date}`]}>
        <Routes>
          <Route path="/plans/:date" element={<PlanWorkbench />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

const mockDraft = {
  draft_id: 'draft_test1',
  draft_version: 'v1',
  trade_date: '2026-04-10',
  title: '2026-04-10 次日计划草稿',
  summary: '市场偏震荡，关注AI板块',
  market_view_json: JSON.stringify({ bias: '震荡' }),
  sector_view_json: JSON.stringify({ main_themes: ['AI算力'] }),
  stock_focus_json: JSON.stringify([]),
  watch_items_json: JSON.stringify([
    {
      subject_code: '300750.SZ',
      subject_name: '宁德时代',
      reason: '回流观察',
      fact_checks: [],
      judgement_checks: [{ label: '主线确认' }],
    },
  ]),
  fact_check_candidates_json: JSON.stringify([{ check_type: 'ret_1d_gte', label: '单日涨幅不低于2%', params: { value: 2 } }]),
  judgement_check_candidates_json: JSON.stringify([{ label: '主线确认', notes: '需盘中确认' }]),
  status: 'ready_for_confirm',
}

const mockPlan = {
  plan_id: 'plan_test1',
  trade_date: '2026-04-10',
  title: '2026-04-10 交易计划',
  market_bias: '震荡',
  status: 'confirmed',
  watch_items_json: JSON.stringify([]),
}

const mockDiagnostics = {
  plan_id: 'plan_test1',
  trade_date: '2026-04-10',
  watch_item_count: 2,
  fact_check_count: 3,
  judgement_check_count: 1,
  data_ready_count: 1,
  missing_data_count: 1,
  unsupported_check_count: 1,
  summary_json: { ready_items: 1, missing_data_items: 1, unsupported_checks: 1 },
  items_json: [
    {
      subject_code: '300750.SZ',
      subject_name: '宁德时代',
      data_ready: false,
      fact_check_results: [
        { check_type: 'northbound_net_positive', label: '北向净买入为正', result: 'missing_data', evidence_json: {} },
        { check_type: 'margin_balance_change_positive', label: '融资余额变化为正', result: 'pass', evidence_json: { total_rzrqye_yi: 12000 } },
        { check_type: 'some_unsupported', label: '某不支持检查', result: 'unsupported', evidence_json: {} },
      ],
      judgement_checks: [{ label: '主线确认' }],
      missing_dependencies: ['北向净买入为正'],
      unsupported_checks: ['某不支持检查'],
    },
  ],
  generated_at: '2026-04-10T20:00:00',
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.listPlanObservations).mockResolvedValue([])
  vi.mocked(api.updatePlanObservation).mockResolvedValue({
    observation_id: 'obs_1',
    title: '已修改观察',
    source_type: 'manual',
    judgements_json: JSON.stringify(['情绪偏分歧']),
  })
  vi.mocked(api.listPlanDrafts).mockResolvedValue([])
  vi.mocked(api.listPlans).mockResolvedValue([])
  vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
  vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
})

async function confirmGeneratedDraft() {
  fireEvent.click(screen.getByText('生成草稿'))
  await screen.findByText('草稿详情')
  fireEvent.click(screen.getByRole('button', { name: '2. 确认计划' }))
  fireEvent.click(screen.getByRole('button', { name: '确认计划' }))
}

async function openSavedPlan(watchItems: string, status = 'confirmed') {
  vi.mocked(api.listPlans).mockResolvedValue([{ ...mockPlan, status, watch_items_json: watchItems }])
  vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)
  renderPage()
  fireEvent.click(await screen.findByText(mockPlan.title))
}

describe('PlanWorkbench', () => {
  it('renders 草稿 step heading and form on initial load', () => {
    renderPage()
    expect(screen.getByText('计划工作台')).toBeInTheDocument()
    expect(screen.getByText('填写观察输入，生成草稿')).toBeInTheDocument()
  })

  it('shows all 4 step indicators', () => {
    renderPage()
    expect(screen.getByText('草稿')).toBeInTheDocument()
    expect(screen.getByText('确认计划')).toBeInTheDocument()
    expect(screen.getByText('诊断')).toBeInTheDocument()
    expect(screen.getByText('复盘')).toBeInTheDocument()
  })

  it('shows draft detail after draft creation', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    renderPage()

    fireEvent.click(screen.getByText('生成草稿'))
    await waitFor(() => {
      expect(screen.getByText('草稿详情')).toBeInTheDocument()
    })
    expect(screen.getByText('2026-04-10 次日计划草稿')).toBeInTheDocument()
    expect(screen.getByText('draft_test1')).toBeInTheDocument()
  })

  it('keeps unsaved edits in both directions and confirms only a manually saved version', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)
    vi.mocked(api.updatePlanDraft).mockImplementation(async (_, input) => ({
      ...mockDraft,
      summary: input.summary,
      draft_version: 'v2',
      watch_items_json: JSON.stringify(input.watch_items),
      fact_check_candidates_json: JSON.stringify(input.fact_check_candidates),
      judgement_check_candidates_json: JSON.stringify(input.judgement_check_candidates),
    }))
    renderPage()
    fireEvent.click(screen.getByText('生成草稿'))
    await screen.findByText('草稿详情')
    expect(screen.queryByText(/重新查看草稿/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '确认计划' })).not.toBeInTheDocument()
    fireEvent.change(screen.getByDisplayValue(mockDraft.summary), { target: { value: '新摘要' } })
    fireEvent.change(screen.getByLabelText('draft-watch-item-reason-0'), { target: { value: '新的观察理由' } })
    fireEvent.change(screen.getByLabelText('draft-fact-check-0-value'), { target: { value: '6' } })
    fireEvent.click(screen.getByRole('button', { name: '2. 确认计划' }))
    expect(screen.getByDisplayValue('新摘要')).toBeInTheDocument()
    expect(screen.getByLabelText('draft-watch-item-reason-0')).toHaveValue('新的观察理由')
    expect(screen.getByRole('button', { name: '确认计划' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('draft-judgement-check-notes-0'), { target: { value: '人工核对' } })
    fireEvent.click(screen.getByRole('button', { name: '1. 草稿' }))
    expect(screen.getByLabelText('draft-judgement-check-notes-0')).toHaveValue('人工核对')
    expect(screen.getByLabelText('draft-fact-check-0-value')).toHaveValue('6')
    expect(api.updatePlanDraft).not.toHaveBeenCalled()
    expect(api.confirmPlan).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
    fireEvent.click(screen.getByRole('button', { name: '2. 确认计划' }))
    const confirm = screen.getByRole('button', { name: '确认计划' })
    await waitFor(() => expect(confirm).toBeEnabled())
    expect(api.updatePlanDraft).toHaveBeenCalledExactlyOnceWith(mockDraft.draft_id, {
      summary: '新摘要', input_by: 'web', expected_version: 'v1',
      watch_items: [expect.objectContaining({ reason: '新的观察理由' })],
      fact_check_candidates: [expect.objectContaining({ params: expect.objectContaining({ value: 6 }) })],
      judgement_check_candidates: [expect.objectContaining({ notes: '人工核对' })],
    })
    expect(api.confirmPlan).not.toHaveBeenCalled()
    fireEvent.click(confirm)
    await screen.findByText('诊断面板')
    expect(api.confirmPlan).toHaveBeenCalledExactlyOnceWith(mockDraft.draft_id, {
      trade_date: mockDraft.trade_date, input_by: 'web', expected_version: 'v2',
    })
  })

  it('does not silently rebase unsaved input onto a refreshed sidebar version', async () => {
    const qc = new QueryClient()
    const latest = { ...mockDraft, draft_version: 'v2', summary: '另一窗口保存的摘要', title: '已更新的同一份草稿' }
    vi.mocked(api.listPlanDrafts).mockResolvedValue([mockDraft])
    vi.mocked(api.updatePlanDraft).mockRejectedValueOnce(new Error('API 409: 草稿已变更'))
    vi.mocked(api.getPlanDraft).mockResolvedValueOnce(latest)
    renderPage(mockDraft.trade_date, qc)
    fireEvent.click(await screen.findByText(mockDraft.title))
    fireEvent.change(screen.getByLabelText('草稿摘要'), { target: { value: '保留这段输入' } })
    act(() => { qc.setQueryData(['plan-drafts', mockDraft.trade_date], [latest]) })
    fireEvent.click(await screen.findByText(latest.title))
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
    await waitFor(() => expect(api.updatePlanDraft).toHaveBeenCalledWith(
      mockDraft.draft_id, expect.objectContaining({ expected_version: 'v1' }),
    ))
    const reload = await screen.findByRole('button', { name: '重新载入最新草稿' })
    expect(screen.getByLabelText('草稿摘要')).toHaveValue('保留这段输入')
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '确认计划' })).toBeDisabled()
    const discard = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    try {
      fireEvent.click(reload)
      expect(api.getPlanDraft).not.toHaveBeenCalled()
      expect(screen.getByLabelText('草稿摘要')).toHaveValue('保留这段输入')
      fireEvent.click(reload)
      await screen.findByDisplayValue(latest.summary)
      expect(screen.getByRole('button', { name: '确认计划' })).toBeEnabled()
      expect(api.confirmPlan).not.toHaveBeenCalled()
    } finally {
      discard.mockRestore()
    }
  })

  it('requires reloading after a stale confirmation and never confirms the new version automatically', async () => {
    vi.mocked(api.listPlanDrafts).mockResolvedValue([mockDraft])
    vi.mocked(api.confirmPlan).mockRejectedValueOnce(new Error('API 409: 草稿已变更'))
    vi.mocked(api.getPlanDraft).mockResolvedValueOnce({ ...mockDraft, summary: '重新核对', draft_version: 'v2' })
    renderPage(mockDraft.trade_date)
    fireEvent.click(await screen.findByText(mockDraft.title))
    const confirm = screen.getByRole('button', { name: '确认计划' })
    fireEvent.click(confirm)
    const reload = await screen.findByRole('button', { name: '重新载入最新草稿' })
    expect(confirm).toBeDisabled()
    fireEvent.click(reload)
    await screen.findByDisplayValue('重新核对')
    expect(confirm).toBeEnabled()
    expect(api.confirmPlan).toHaveBeenCalledTimes(1)
    expect(api.updatePlanDraft).not.toHaveBeenCalled()
  })

  it('blocks writes when the server did not provide a draft version', async () => {
    vi.mocked(api.listPlanDrafts).mockResolvedValue([{ ...mockDraft, draft_version: undefined }])
    renderPage(mockDraft.trade_date)
    fireEvent.click(await screen.findByText(mockDraft.title))
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '确认计划' })).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('缺少草稿版本')
  })

  it('keeps advanced edits and invalid text across steps without confirming a stale version', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    renderPage()
    fireEvent.click(screen.getByText('生成草稿'))
    fireEvent.click(await screen.findByText('高级 JSON 编辑'))
    const raw = JSON.stringify([{ subject_name: '原名称', reason: '手工修改', subject_type: 'sector' }])
    fireEvent.change(screen.getByLabelText('Draft Watch Items JSON'), { target: { value: raw } })
    fireEvent.change(screen.getByLabelText('Fact Check Candidates JSON'), { target: { value: '[{' } })
    fireEvent.click(screen.getByRole('button', { name: '2. 确认计划' }))
    expect(screen.getByLabelText('Draft Watch Items JSON')).toHaveValue(raw)
    expect(screen.getByLabelText('Fact Check Candidates JSON')).toHaveValue('[{')
    expect(screen.getByRole('button', { name: '确认计划' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('draft-watch-item-name-0'), { target: { value: '新名称' } })
    fireEvent.click(screen.getByRole('button', { name: '1. 草稿' }))
    expect(screen.getByLabelText('draft-watch-item-reason-0')).toHaveValue('手工修改')
    expect(screen.getByLabelText('Fact Check Candidates JSON')).toHaveValue('[{')
    expect(api.updatePlanDraft).not.toHaveBeenCalled()
    expect(api.confirmPlan).not.toHaveBeenCalled()
  })

  it('ignores an older in-flight list after saving a draft and switching back to it', async () => {
    const qc = new QueryClient()
    const other = { ...mockDraft, draft_id: 'other', title: '草稿乙' }
    const saved = { ...mockDraft, summary: '最新已保存的内容' }
    const stale = [mockDraft, other]
    qc.setQueryData(['plan-drafts', mockDraft.trade_date], stale)
    let reply!: (records: typeof stale) => void
    vi.mocked(api.listPlanDrafts).mockReturnValueOnce(new Promise(resolve => { reply = resolve }))
    vi.mocked(api.updatePlanDraft).mockResolvedValue(saved)
    renderPage(mockDraft.trade_date, qc)
    fireEvent.click(await screen.findByText(mockDraft.title))
    await waitFor(() => expect(api.listPlanDrafts).toHaveBeenCalled())
    fireEvent.change(screen.getByLabelText('草稿摘要'), { target: { value: saved.summary } })
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认计划' })).toBeEnabled())
    await act(async () => { reply(stale) })
    await waitFor(() => expect(qc.isFetching()).toBe(0))
    expect(qc.getQueryData(['plan-drafts', mockDraft.trade_date])).toContainEqual(saved)
    fireEvent.click(screen.getByText(other.title))
    fireEvent.click(screen.getByText(mockDraft.title))
    expect(screen.getByLabelText('草稿摘要')).toHaveValue(saved.summary)
    expect(api.confirmPlan).not.toHaveBeenCalled()
  })

  it('retains the confirmed plan when review finishes before the refreshed list arrives', async () => {
    const old = { ...mockPlan, plan_id: 'previous', title: '旧计划' }
    let resolveList!: (rows: typeof mockPlan[]) => void
    vi.mocked(api.listPlans).mockResolvedValueOnce([old]).mockReturnValueOnce(
      new Promise<typeof mockPlan[]>(resolve => { resolveList = resolve }),
    )
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)
    vi.mocked(api.reviewPlan).mockResolvedValueOnce({ plan_id: mockPlan.plan_id })
    renderPage()
    await screen.findByText(old.title)
    await confirmGeneratedDraft()
    const review = screen.getByRole('button', { name: '4. 复盘' })
    await waitFor(() => expect(review).toBeEnabled())
    fireEvent.click(review)
    fireEvent.click(screen.getByRole('button', { name: '提交复盘' }))
    await screen.findByText(/复盘已写入/)
    await waitFor(() => expect(screen.getByLabelText('交易日')).toBeEnabled())
    await act(async () => { resolveList([mockPlan, old]) })
    expect(screen.getByRole('button', { name: /交易计划 reviewed/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /旧计划 draft/ })).toBeInTheDocument()
    expect(api.reviewPlan).toHaveBeenCalledOnce()
  })

  it('locks conflicting actions until a formal edit and diagnostic refresh complete', async () => {
    let finish!: (plan: typeof mockPlan) => void
    vi.mocked(api.updatePlan).mockReturnValueOnce(new Promise<typeof mockPlan>(resolve => { finish = resolve }))
    vi.mocked(api.listPlanDrafts).mockResolvedValue([mockDraft])
    await openSavedPlan('[]')
    await waitFor(() => expect(api.getPlanDiagnostics).toHaveBeenCalledOnce())
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
    await screen.findByText('保存中...')
    await waitFor(() => expect(screen.getByLabelText('交易日')).toBeDisabled())
    expect(screen.getByText('进入复盘 →')).toBeDisabled()
    expect(screen.getByRole('button', { name: /4\. 复盘/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /次日计划草稿 ready_for_confirm/ })).toBeDisabled()
    finish(mockPlan)
    await waitFor(() => expect(screen.getByText('进入复盘 →')).toBeEnabled())
    expect(api.getPlanDiagnostics).toHaveBeenCalledTimes(2)
  })

  it('discards a slow initial diagnosis after the plan is saved', async () => {
    let reply!: (data: typeof mockDiagnostics) => void
    vi.mocked(api.getPlanDiagnostics).mockReturnValueOnce(new Promise(resolve => { reply = resolve }))
    await openSavedPlan('[]')
    await screen.findByText('诊断加载中...')
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
    await waitFor(() => expect(api.getPlanDiagnostics).toHaveBeenCalledTimes(2))
    await act(async () => { reply({ ...mockDiagnostics, generated_at: '修改前的诊断' }) })
    await screen.findByText('诊断面板')
    expect(screen.queryByText(/修改前的诊断/)).toBeNull()
  })

  it('keeps a decimal point and trailing zeros while entering a threshold', async () => {
    await openSavedPlan('[{"fact_checks":[{"check_type":"ret_5d_gte","params":{"value":2}}]}]')
    const input = screen.getByLabelText('fact-check-0-0-value') as HTMLInputElement
    fireEvent.change(input, { target: { value: '' } })
    for (const key of '1.05') fireEvent.change(input, { target: { value: input.value + key } })
    expect(input).toHaveValue('1.05')
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
    await waitFor(() => expect(api.updatePlan).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updatePlan).mock.calls[0][1].watch_items?.[0].fact_checks?.[0].params?.value).toBe(1.05)
  })

  it('isolates review inputs and locks edits until submission ends', async () => {
    const first = { ...mockPlan, status: 'reviewed' }
    const second = { ...first, plan_id: 'plan_B', title: '另一份正式计划' }
    vi.mocked(api.listPlans).mockResolvedValue([first, second])
    let finish!: (result: { review_id: string; plan_id: string }) => void
    vi.mocked(api.reviewPlan).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    renderPage()
    fireEvent.click(await screen.findByText(first.title))
    fireEvent.change(screen.getByPlaceholderText(/计划整体执行情况/), { target: { value: '第一份计划的复盘' } })
    fireEvent.click(screen.getByText(second.title))
    expect(screen.getByPlaceholderText(/计划整体执行情况/)).toHaveValue('')
    fireEvent.click(screen.getByText('提交复盘'))
    await waitFor(() => expect(screen.getByRole('button', { name: '保存计划' })).toBeDisabled())
    expect(screen.getByRole('button', { name: /交易计划 reviewed/ })).toBeDisabled()
    finish({ review_id: 'review_B', plan_id: second.plan_id })
    await waitFor(() => expect(screen.getByLabelText('交易日')).toBeEnabled())
    fireEvent.click(screen.getByText(first.title))
    expect(screen.getByPlaceholderText(/计划整体执行情况/)).toHaveValue('')
  })

  it('retains numeric priority strings and rejects invalid explicit numeric thresholds', async () => {
    const check = { priority: '3', check_type: 'ret_1d_gte', params: { value: '2' } }
    const original = [{ priority: '2', fact_checks: [check] }]
    await openSavedPlan(JSON.stringify(original))
    const editor = screen.getByLabelText('Watch Items JSON')
    expect(JSON.parse((editor as HTMLTextAreaElement).value)).toEqual(original)
    const button = screen.getByRole('button', { name: '保存计划' })
    fireEvent.change(screen.getByLabelText('fact-check-0-0-value'), { target: { value: 'abc' } })
    expect(button).toBeDisabled()
    for (const value of ['', '  ', null, '1e999', false, '0xff']) {
      const items = [{ fact_checks: [{ ...check, params: { value } }] }]
      fireEvent.change(editor, { target: { value: JSON.stringify(items) } })
      expect(button).toBeDisabled()
    }
    expect(api.updatePlan).not.toHaveBeenCalled()
    fireEvent.change(editor, { target: { value: JSON.stringify(original) } })
    fireEvent.click(button)
    await waitFor(() => expect(api.updatePlan).toHaveBeenCalledWith(
      mockPlan.plan_id, expect.objectContaining({ watch_items: original }),
    ))
  })

  it('requires manually saving legacy judgements and valid thresholds before confirming', async () => {
    const legacy = { ...mockDraft, watch_items_json: '[{"judgement_checks":["主线确认"]}]' }
    vi.mocked(api.listPlanDrafts).mockResolvedValue([legacy])
    vi.mocked(api.updatePlanDraft).mockResolvedValue({
      ...legacy, watch_items_json: '[{"judgement_checks":[{"label":"主线确认","notes":""}]}]',
    })
    renderPage()
    fireEvent.click(await screen.findByText(legacy.title))
    const confirm = screen.getByRole('button', { name: '确认计划' })
    const save = screen.getByRole('button', { name: '保存草稿' })
    expect(confirm).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('旧版主观判断')
    const threshold = screen.getByLabelText('draft-fact-check-0-value')
    fireEvent.change(threshold, { target: { value: '' } })
    expect(save).toBeDisabled()
    fireEvent.change(threshold, { target: { value: '2' } })
    fireEvent.click(save)
    await waitFor(() => expect(confirm).toBeEnabled())
    expect(api.updatePlanDraft).toHaveBeenCalledWith(legacy.draft_id, expect.objectContaining({
      watch_items: [{ judgement_checks: [{ label: '主线确认', notes: '' }] }],
    }))
    expect(api.confirmPlan).not.toHaveBeenCalled()
  })

  it('waits for a manual save to finish and reopens the saved version from recent drafts', async () => {
    const other = { ...mockDraft, draft_id: 'draft_other', title: '另一份草稿' }
    const saved = { ...mockDraft, summary: '已更新的摘要' }
    let finishSave!: (draft: typeof saved) => void
    vi.mocked(api.listPlanDrafts).mockResolvedValue([mockDraft, other])
    vi.mocked(api.updatePlanDraft).mockReturnValueOnce(new Promise<typeof saved>(resolve => { finishSave = resolve }))
    renderPage()
    fireEvent.click(await screen.findByText(mockDraft.title))
    fireEvent.change(screen.getByDisplayValue(mockDraft.summary), { target: { value: saved.summary } })
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
    await screen.findByText('保存中...')
    const otherDraft = screen.getByRole('button', { name: /另一份草稿/ })
    await waitFor(() => expect(otherDraft).toBeDisabled())
    fireEvent.click(otherDraft)
    expect(screen.getByDisplayValue(saved.summary)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '1. 草稿' }))
    fireEvent.click(screen.getByRole('button', { name: '2. 确认计划' }))
    expect(screen.getByRole('button', { name: '确认计划' })).toBeDisabled()
    finishSave(saved)
    await waitFor(() => expect(screen.getByRole('button', { name: '确认计划' })).toBeEnabled())
    await waitFor(() => expect(otherDraft).toBeEnabled())
    fireEvent.click(otherDraft)
    fireEvent.click(screen.getByText(mockDraft.title))
    expect(screen.getByDisplayValue(saved.summary)).toBeInTheDocument()
    expect(api.updatePlanDraft).toHaveBeenCalledTimes(1)
    expect(api.confirmPlan).not.toHaveBeenCalled()
  })

  it('prevents a second selection or a date change while confirming the saved draft', async () => {
    let finishConfirm!: (plan: typeof mockPlan) => void
    vi.mocked(api.listPlanDrafts).mockResolvedValue([mockDraft])
    vi.mocked(api.listPlans).mockResolvedValue([mockPlan])
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)
    vi.mocked(api.confirmPlan).mockReturnValueOnce(new Promise<typeof mockPlan>(resolve => { finishConfirm = resolve }))
    renderPage()
    fireEvent.click(await screen.findByText(mockDraft.title))
    const confirm = screen.getByRole('button', { name: '确认计划' })
    fireEvent.click(confirm)
    await screen.findByText('确认中...')
    await waitFor(() => expect(screen.getByLabelText('交易日')).toBeDisabled())
    expect(screen.getByRole('button', { name: /交易计划 confirmed/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /次日计划草稿 ready_for_confirm/ })).toBeDisabled()
    expect(confirm).toBeDisabled()
    finishConfirm(mockPlan)
    await screen.findByText('诊断面板')
    await waitFor(() => expect(screen.getByLabelText('交易日')).toBeEnabled())
    expect(api.confirmPlan).toHaveBeenCalledTimes(1)
    expect(api.updatePlanDraft).not.toHaveBeenCalled()
  })

  it('keeps a malformed watch item editable as text without wiping the rest of the draft', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    renderPage()
    fireEvent.click(screen.getByText('生成草稿'))
    const raw = await screen.findByLabelText('Draft Watch Items JSON')
    const invalid = '[{"subject_name":{"value":"测试"}}]'
    fireEvent.change(raw, { target: { value: invalid } })
    fireEvent.click(screen.getByRole('button', { name: '2. 确认计划' }))
    expect(screen.getByRole('alert')).toHaveTextContent('观察清单')
    expect(screen.getByLabelText('Draft Watch Items JSON')).toHaveValue(invalid)
    expect(screen.getByRole('button', { name: '确认计划' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled()
    fireEvent.change(raw, { target: { value: '[]' } })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeEnabled()
    expect(api.updatePlanDraft).not.toHaveBeenCalled()
    expect(api.confirmPlan).not.toHaveBeenCalled()
  })

  it('preserves unsupported checks and blocks invalid candidate JSON before confirmation', async () => {
    vi.mocked(api.listPlanDrafts).mockResolvedValue([mockDraft])
    renderPage()
    fireEvent.click(await screen.findByText(mockDraft.title))
    fireEvent.click(screen.getByText('高级 JSON 编辑'))
    const raw = screen.getByLabelText('Fact Check Candidates JSON')
    for (const invalid of ['[{}]', '[{"check_type":"unknown"}]', '[{"check_type":"x","label":"原文","params":[]}]']) {
      fireEvent.change(raw, { target: { value: invalid } })
      expect(raw).toHaveValue(invalid)
      expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled()
      expect(screen.getByRole('button', { name: '确认计划' })).toBeDisabled()
    }
    fireEvent.change(raw, { target: { value: '[{"check_type":"constructor","label":"历史条件"}]' } })
    expect(screen.getByLabelText('draft-fact-check-type-0')).toHaveValue('constructor')
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeEnabled()
    expect(api.updatePlanDraft).not.toHaveBeenCalled()
    expect(api.confirmPlan).not.toHaveBeenCalled()
  })

  it('retains edits after a failed save and isolates different draft IDs', async () => {
    const other = { ...mockDraft, draft_id: 'draft_other', title: '另一份草稿', summary: '另一份摘要' }
    vi.mocked(api.listPlanDrafts).mockResolvedValue([mockDraft, other])
    vi.mocked(api.updatePlanDraft).mockRejectedValueOnce(new Error('草稿保存失败'))
    renderPage()
    fireEvent.click(await screen.findByText(mockDraft.title))
    fireEvent.change(screen.getByDisplayValue(mockDraft.summary), { target: { value: '待保存的摘要' } })
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
    await screen.findByText('草稿保存失败')
    fireEvent.click(screen.getByRole('button', { name: '1. 草稿' }))
    fireEvent.click(screen.getByRole('button', { name: '2. 确认计划' }))
    expect(screen.getByDisplayValue('待保存的摘要')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '确认计划' })).toBeDisabled()
    fireEvent.click(screen.getByText(other.title))
    expect(screen.getByDisplayValue(other.summary)).toBeInTheDocument()
    expect(screen.queryByDisplayValue('待保存的摘要')).not.toBeInTheDocument()
    expect(api.confirmPlan).not.toHaveBeenCalled()
  })

  it('shows recent draft and plan cards from list endpoints', async () => {
    vi.mocked(api.listPlanObservations).mockResolvedValue([
      { observation_id: 'obs_1', title: '盘后观察', source_type: 'manual' },
    ])
    vi.mocked(api.listPlanDrafts).mockResolvedValue([mockDraft])
    vi.mocked(api.listPlans).mockResolvedValue([mockPlan])

    renderPage()

    await waitFor(() => {
      expect(api.listPlanObservations).toHaveBeenCalled()
      expect(api.listPlanDrafts).toHaveBeenCalled()
      expect(api.listPlans).toHaveBeenCalled()
    })
    await waitFor(() => {
      expect(screen.getByText('盘后观察')).toBeInTheDocument()
    })
    expect(screen.getByText('2026-04-10 次日计划草稿')).toBeInTheDocument()
    expect(screen.getByText('2026-04-10 交易计划')).toBeInTheDocument()
  })

  it('saves edited observation title and judgements', async () => {
    vi.mocked(api.listPlanObservations).mockResolvedValue([
      {
        observation_id: 'obs_1',
        title: '盘后观察',
        source_type: 'manual',
        judgements_json: JSON.stringify(['原始判断']),
      },
    ])

    renderPage()

    await waitFor(() => {
      expect(screen.getByText('盘后观察')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByText('盘后观察'))
    await waitFor(() => {
      expect(screen.getByText('编辑 observation')).toBeInTheDocument()
    })

    fireEvent.change(screen.getByDisplayValue('盘后观察'), {
      target: { value: '已修改观察' },
    })
    fireEvent.change(screen.getByDisplayValue('原始判断'), {
      target: { value: '情绪偏分歧' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存 observation' }))

    await waitFor(() => {
      expect(api.updatePlanObservation).toHaveBeenCalledWith('obs_1', expect.objectContaining({
        title: '已修改观察',
        judgements: ['情绪偏分歧'],
      }))
    })
  })

  it('shows diagnostics with missing_data label in orange context', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue(mockPlan)
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()
    await waitFor(() => {
      expect(screen.getByText('诊断面板')).toBeInTheDocument()
    })

    await waitFor(() => {
      expect(screen.getAllByText('数据缺失').length).toBeGreaterThan(0)
    })
    expect(screen.getAllByText('暂不支持').length).toBeGreaterThan(0)
    expect(screen.getByText('通过')).toBeInTheDocument()
  })

  it('shows judgement_checks labeled as 需人工判断, not pass/fail', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue(mockPlan)
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => {
      expect(screen.getByText('需人工判断')).toBeInTheDocument()
    })
    expect(screen.getByText('主线确认')).toBeInTheDocument()
    expect(screen.getAllByText('需人工判断').length).toBeGreaterThan(0)
  })

  it('keeps unsaved plan fields and the review summary when switching steps in both directions', async () => {
    const item = { subject_type: 'stock', reason: '原理由', trigger_conditions: ['原条件'] }
    await openSavedPlan(JSON.stringify([item]))
    const toReview = () => fireEvent.click(screen.getByRole('button', { name: '4. 复盘' }))
    const toDiagnosis = () => fireEvent.click(screen.getByRole('button', { name: '3. 诊断' }))

    fireEvent.change(screen.getByDisplayValue(mockPlan.title), { target: { value: '未保存的标题' } })
    fireEvent.change(screen.getByDisplayValue('震荡'), { target: { value: '分歧' } })
    fireEvent.change(screen.getByLabelText('watch-item-reason-0'), { target: { value: '新理由' } })
    toReview()
    expect(screen.getByDisplayValue('未保存的标题')).toBeInTheDocument()
    expect(screen.getByDisplayValue('分歧')).toBeInTheDocument()
    expect(screen.getByLabelText('watch-item-reason-0')).toHaveValue('新理由')
    fireEvent.change(screen.getByLabelText('trigger-condition-0-0'), { target: { value: '新条件' } })
    fireEvent.change(screen.getByPlaceholderText(/计划整体执行情况/), { target: { value: '待核对的总结' } })

    toDiagnosis()
    expect(screen.getByLabelText('trigger-condition-0-0')).toHaveValue('新条件')
    expect(screen.queryByRole('button', { name: '提交复盘' })).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/计划整体执行情况/)).not.toBeInTheDocument()
    expect(api.updatePlan).not.toHaveBeenCalled()
    expect(api.reviewPlan).not.toHaveBeenCalled()
    expect(api.confirmPlan).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
    await waitFor(() => expect(api.updatePlan).toHaveBeenCalledExactlyOnceWith(mockPlan.plan_id, {
      title: '未保存的标题', market_bias: '分歧', input_by: 'web',
      watch_items: [expect.objectContaining({ reason: '新理由', trigger_conditions: ['新条件'] })],
    }))
    await waitFor(() => expect(screen.getByRole('button', { name: '4. 复盘' })).toBeEnabled())
    toReview()
    expect(screen.getByPlaceholderText(/计划整体执行情况/)).toHaveValue('待核对的总结')
    expect(api.reviewPlan).not.toHaveBeenCalled()
    vi.mocked(api.reviewPlan).mockResolvedValueOnce({ plan_id: mockPlan.plan_id })
    fireEvent.click(screen.getByRole('button', { name: '提交复盘' }))
    await screen.findByText(/复盘已写入/)
    expect(api.reviewPlan).toHaveBeenCalledExactlyOnceWith(mockPlan.plan_id, {
      trade_date: mockPlan.trade_date, outcome_summary: '待核对的总结', input_by: 'web',
    })
    await waitFor(() => expect(screen.getByRole('button', { name: '3. 诊断' })).toBeEnabled())
    toDiagnosis()
    toReview()
    expect(screen.getByText(/复盘已写入/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '提交复盘' })).not.toBeInTheDocument()
  })

  it('locks a pending review and retains its text after failure and a round trip', async () => {
    let failSubmit!: (error: Error) => void
    vi.mocked(api.reviewPlan).mockReturnValueOnce(new Promise((_, reject) => { failSubmit = reject }))
    await openSavedPlan('[]')
    const toReview = () => fireEvent.click(screen.getByRole('button', { name: '4. 复盘' }))
    const toDiagnosis = () => fireEvent.click(screen.getByRole('button', { name: '3. 诊断' }))
    toReview()
    fireEvent.change(screen.getByPlaceholderText(/计划整体执行情况/), { target: { value: '保留这份总结' } })
    fireEvent.click(screen.getByRole('button', { name: '提交复盘' }))
    await screen.findByText('提交中...')
    await waitFor(() => expect(screen.getByRole('button', { name: '3. 诊断' })).toBeDisabled())
    expect(screen.getByRole('button', { name: '提交中...' })).toBeDisabled()
    expect(screen.getByPlaceholderText(/计划整体执行情况/)).toBeDisabled()
    failSubmit(new Error('复盘提交失败'))
    await screen.findByText('复盘提交失败')
    await waitFor(() => expect(screen.getByRole('button', { name: '3. 诊断' })).toBeEnabled())
    toDiagnosis()
    await screen.findByRole('heading', { name: '诊断面板' })
    toReview()
    expect(await screen.findByText('复盘提交失败')).toBeInTheDocument()
    expect(screen.getByPlaceholderText(/计划整体执行情况/)).toHaveValue('保留这份总结')
    expect(screen.getByPlaceholderText(/计划整体执行情况/)).toBeEnabled()
    expect(screen.getByRole('button', { name: '提交复盘' })).toBeEnabled()
    expect(api.reviewPlan).toHaveBeenCalledTimes(1)
  })

  it('isolates unsaved edits, review text and submission feedback by plan ID', async () => {
    const first = { ...mockPlan, status: 'reviewed' }
    const second = { ...first, plan_id: 'plan_test2', title: '第二份计划' }
    vi.mocked(api.listPlans).mockResolvedValue([first, second])
    vi.mocked(api.reviewPlan).mockResolvedValueOnce({ plan_id: second.plan_id })
    renderPage()
    fireEvent.click(await screen.findByText(first.title))
    fireEvent.change(screen.getByDisplayValue(first.title), { target: { value: '第一份修改' } })
    fireEvent.change(screen.getByPlaceholderText(/计划整体执行情况/), { target: { value: '第一份总结' } })

    fireEvent.click(screen.getByText(second.title))
    expect(screen.getByDisplayValue(second.title)).toBeInTheDocument()
    expect(screen.getByPlaceholderText(/计划整体执行情况/)).toHaveValue('')
    expect(api.updatePlan).not.toHaveBeenCalled()
    expect(api.reviewPlan).not.toHaveBeenCalled()
    fireEvent.change(screen.getByPlaceholderText(/计划整体执行情况/), { target: { value: '第二份总结' } })
    fireEvent.click(screen.getByRole('button', { name: '提交复盘' }))
    await screen.findByText(/复盘已写入/)
    expect(api.reviewPlan).toHaveBeenCalledExactlyOnceWith(second.plan_id, {
      trade_date: second.trade_date, outcome_summary: '第二份总结', input_by: 'web',
    })

    await waitFor(() => expect(screen.getByLabelText('交易日')).toBeEnabled())
    fireEvent.click(screen.getByText(first.title))
    expect(screen.queryByText(/复盘已写入/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '提交复盘' })).toBeEnabled()
  })

  it('submits review and shows success message', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue(mockPlan)
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)
    vi.mocked(api.reviewPlan).mockResolvedValue({
      review_id: 'plan_review_x',
      plan_id: 'plan_test1',
    })

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByText('进入复盘 →')).toBeInTheDocument())
    fireEvent.click(screen.getByText('进入复盘 →'))

    // "复盘" 在步骤指示器和标题中都存在，只需确认页面有"提交复盘"按钮
    await waitFor(() => expect(screen.getByRole('button', { name: '提交复盘' })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '提交复盘' }))

    await waitFor(() => {
      expect(screen.getByText(/复盘已写入/)).toBeInTheDocument()
    })
  })

  it('saves edited draft summary', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue({
      ...mockDraft,
      summary: '更新后的草稿摘要',
    })

    renderPage()

    fireEvent.click(screen.getByText('生成草稿'))
    await waitFor(() => expect(screen.getByText('草稿详情')).toBeInTheDocument())

    fireEvent.change(screen.getByDisplayValue('市场偏震荡，关注AI板块'), {
      target: { value: '更新后的草稿摘要' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))

    await waitFor(() => {
      expect(api.updatePlanDraft).toHaveBeenCalledWith('draft_test1', expect.objectContaining({
        summary: '更新后的草稿摘要',
      }))
    })
  })

  it('saves edited draft watch items and candidate checks', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue({
      ...mockDraft,
      watch_items_json: JSON.stringify([
        {
          subject_code: '002594.SZ',
          subject_name: '比亚迪',
          reason: '趋势观察',
        },
      ]),
    })

    renderPage()

    fireEvent.click(screen.getByText('生成草稿'))
    await waitFor(() => expect(screen.getByText('草稿详情')).toBeInTheDocument())

    fireEvent.change(screen.getByLabelText('Draft Watch Items JSON'), {
      target: {
        value: JSON.stringify([
          {
            subject_code: '002594.SZ',
            subject_name: '比亚迪',
            reason: '趋势观察',
          },
        ], null, 2),
      },
    })
    fireEvent.change(screen.getByLabelText('Fact Check Candidates JSON'), {
      target: {
        value: JSON.stringify([
          { check_type: 'ret_5d_gte', label: '五日涨幅不低于5%', params: { value: 5 } },
        ], null, 2),
      },
    })
    fireEvent.change(screen.getByLabelText('Judgement Check Candidates JSON'), {
      target: {
        value: JSON.stringify([
          { label: '是否具备带动性', notes: '需结合承接判断' },
        ], null, 2),
      },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))

    await waitFor(() => {
      expect(api.updatePlanDraft).toHaveBeenCalledWith('draft_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            subject_code: '002594.SZ',
            subject_name: '比亚迪',
          }),
        ],
        fact_check_candidates: [
          expect.objectContaining({
            check_type: 'ret_5d_gte',
          }),
        ],
        judgement_check_candidates: [
          expect.objectContaining({
            label: '是否具备带动性',
          }),
        ],
      }))
    })
  })

  it('edits draft candidates from structured editor', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)

    renderPage()

    fireEvent.click(screen.getByText('生成草稿'))
    await waitFor(() => expect(screen.getByText('草稿详情')).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: '新增观察项' }))
    fireEvent.change(screen.getByLabelText('draft-watch-item-code-1'), {
      target: { value: '002594.SZ' },
    })
    fireEvent.change(screen.getByLabelText('draft-watch-item-name-1'), {
      target: { value: '比亚迪' },
    })
    fireEvent.change(screen.getByLabelText('draft-watch-item-reason-1'), {
      target: { value: '趋势观察' },
    })

    fireEvent.click(screen.getByRole('button', { name: '新增候选项' }))
    fireEvent.change(screen.getByLabelText('draft-fact-check-type-1'), {
      target: { value: 'ret_5d_gte' },
    })
    fireEvent.change(screen.getByLabelText('draft-fact-check-label-1'), {
      target: { value: '五日涨幅不低于5%' },
    })
    fireEvent.change(screen.getByLabelText('draft-fact-check-1-value'), {
      target: { value: '5' },
    })

    fireEvent.click(screen.getByRole('button', { name: '新增候选判断' }))
    fireEvent.change(screen.getByLabelText('draft-judgement-check-template-1'), {
      target: { value: '是否具备带动性' },
    })
    fireEvent.change(screen.getByLabelText('draft-judgement-check-notes-1'), {
      target: { value: '需结合承接判断' },
    })

    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))

    await waitFor(() => {
      expect(api.updatePlanDraft).toHaveBeenCalledWith('draft_test1', expect.objectContaining({
        watch_items: expect.arrayContaining([
          expect.objectContaining({
            subject_code: '002594.SZ',
            subject_name: '比亚迪',
          }),
        ]),
        fact_check_candidates: expect.arrayContaining([
          expect.objectContaining({
            check_type: 'ret_5d_gte',
            label: '五日涨幅不低于5%',
            params: expect.objectContaining({ value: 5 }),
          }),
        ]),
        judgement_check_candidates: expect.arrayContaining([
          expect.objectContaining({
            label: '是否具备带动性',
            notes: '需结合承接判断',
          }),
        ]),
      }))
    })
  })

  it('saves edited plan title and market bias', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue(mockPlan)
    vi.mocked(api.updatePlan).mockResolvedValue({
      ...mockPlan,
      title: '更新后的正式计划',
      market_bias: '分歧',
    })
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByRole('button', { name: '保存计划' })).toBeInTheDocument())
    fireEvent.change(screen.getByDisplayValue('2026-04-10 交易计划'), {
      target: { value: '更新后的正式计划' },
    })
    fireEvent.change(screen.getByDisplayValue('震荡'), {
      target: { value: '分歧' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        title: '更新后的正式计划',
        market_bias: '分歧',
      }))
    })
  })

  it('keeps structured and advanced editing in draft, diagnosis and review', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({ ...mockPlan, watch_items_json: mockDraft.watch_items_json })
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)
    renderPage()
    fireEvent.click(screen.getByText('生成草稿'))
    expect(await screen.findByLabelText('Draft Watch Items JSON')).toBeInTheDocument()
    expect(screen.getByText('高级 JSON 编辑')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '2. 确认计划' }))
    expect(api.confirmPlan).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认计划' }))

    await screen.findByRole('button', { name: '保存计划' })
    expect(screen.getByText('高级 JSON 编辑')).toBeInTheDocument()
    expect(screen.getByLabelText('Watch Items JSON')).toBeInTheDocument()
    expect(screen.getByLabelText('观察对象类型')).toHaveValue('stock')
    fireEvent.click(screen.getByText('进入复盘 →'))
    expect(screen.getByRole('button', { name: '提交复盘' })).toBeInTheDocument()
    expect(screen.getByText('高级 JSON 编辑')).toBeInTheDocument()
    expect(screen.getByLabelText('Watch Items JSON')).toBeInTheDocument()
    expect(screen.getByLabelText('观察对象类型')).toHaveValue('stock')
    expect(api.confirmPlan).toHaveBeenCalledTimes(1)
    expect(api.updatePlan).not.toHaveBeenCalled()
    expect(api.reviewPlan).not.toHaveBeenCalled()
  })

  it('saves the selected subject type with the latest form edits and existing conditions', async () => {
    const item = {
      subject_type: 'market', subject_code: 'test', subject_name: '观察示例',
      reason: '原理由', priority: 1,
      fact_checks: [{ check_type: 'sector_change_positive', label: '板块上涨', params: { sector_name: '示例' }, priority: 1 }],
      judgement_checks: [{ label: '主线确认', notes: '人工核对', source: 'legacy' }],
      trigger_conditions: ['条件一'], invalidations: ['条件二'],
      source_id: 'original',
    }
    await openSavedPlan(JSON.stringify([item]))
    const type = screen.getByLabelText('观察对象类型')
    expect(type).toHaveValue('market')
    for (const name of ['个股', '板块', '市场', '指数']) {
      expect(screen.getByRole('option', { name })).toBeInTheDocument()
    }
    fireEvent.change(screen.getByLabelText('watch-item-reason-0'), { target: { value: '新理由' } })
    fireEvent.change(type, { target: { value: 'sector' } })
    fireEvent.change(screen.getByLabelText('watch-item-priority-0'), { target: { value: '2' } })
    expect(api.updatePlan).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => expect(api.updatePlan).toHaveBeenCalledExactlyOnceWith(mockPlan.plan_id, {
      title: mockPlan.title, market_bias: mockPlan.market_bias, input_by: 'web',
      watch_items: [{ ...item, subject_type: 'sector', reason: '新理由', priority: 2 }],
    }))
    expect(api.confirmPlan).not.toHaveBeenCalled()
    expect(api.updatePlanDraft).not.toHaveBeenCalled()
  })

  it('preserves an unrecognized historical subject type when another item changes in review', async () => {
    const oldCheck = { check_type: 'unknown_check', label: '历史检查', params: { key: 'original' }, priority: 1 }
    await openSavedPlan(JSON.stringify([
      { subject_type: 'legacy_topic', subject_name: '旧条目', fact_checks: [oldCheck] },
      { subject_type: 'sector', subject_name: '第二条' },
    ]), 'reviewed')
    const [oldType, nextType] = screen.getAllByLabelText('观察对象类型')
    expect(oldType).toHaveValue('legacy_topic')
    expect(nextType).toHaveValue('sector')
    expect(screen.getByLabelText('fact-check-type-0-0')).toHaveValue('unknown_check')
    fireEvent.change(nextType, { target: { value: 'index' } })
    fireEvent.click(screen.getByLabelText('watch-item-move-up-1'))
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
    await waitFor(() => expect(api.updatePlan).toHaveBeenCalledWith(mockPlan.plan_id, expect.objectContaining({
      watch_items: [
        expect.objectContaining({ subject_type: 'index', subject_name: '第二条' }),
        expect.objectContaining({ subject_type: 'legacy_topic', subject_name: '旧条目', fact_checks: [oldCheck] }),
      ],
    })))
    expect(api.reviewPlan).not.toHaveBeenCalled()
  })

  it('reopens the saved form from recent plans after switching plans', async () => {
    const first = { ...mockPlan, watch_items_json: JSON.stringify([{ subject_type: 'stock' }]) }
    const second = { ...mockPlan, plan_id: 'plan_test2', title: '第二份计划' }
    vi.mocked(api.listPlans).mockResolvedValue([first, second])
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)
    vi.mocked(api.updatePlan).mockImplementation(async (_, data) => ({
      ...first, title: data.title, watch_items_json: JSON.stringify(data.watch_items),
    }))
    renderPage()
    fireEvent.click(await screen.findByText(first.title))
    fireEvent.change(screen.getByLabelText('观察对象类型'), { target: { value: 'market' } })
    fireEvent.change(screen.getByLabelText('watch-item-reason-0'), { target: { value: '更新后的理由' } })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
    await waitFor(() => expect(api.updatePlan).toHaveBeenCalledTimes(1))
    await screen.findByRole('button', { name: '保存计划' })
    fireEvent.click(screen.getByText(second.title))
    expect(screen.queryByLabelText('观察对象类型')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText(first.title))
    expect(screen.getByLabelText('观察对象类型')).toHaveValue('market')
    expect(screen.getByLabelText('watch-item-reason-0')).toHaveValue('更新后的理由')
    expect(api.updatePlan).toHaveBeenCalledTimes(1)
  })

  it('saves edited watch_items json in plan editor', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '回流观察',
          fact_checks: [],
          judgement_checks: [],
        },
      ]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '更新后的观察',
          fact_checks: [{ check_type: 'ret_1d_gte', label: '单日涨幅不低于2%', params: { value: 2 } }],
          judgement_checks: [],
        },
      ]),
    })
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()
    await waitFor(() => expect(screen.getByLabelText('Watch Items JSON')).toBeInTheDocument())
    fireEvent.change(screen.getByLabelText('Watch Items JSON'), {
      target: {
        value: JSON.stringify([
          {
            subject_code: '300750.SZ',
            subject_name: '宁德时代',
            reason: '更新后的观察',
            fact_checks: [{ check_type: 'ret_1d_gte', label: '单日涨幅不低于2%', params: { value: 2 } }],
            judgement_checks: [],
          },
        ], null, 2),
      },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            reason: '更新后的观察',
          }),
        ],
      }))
    })
  })

  it('shows validation error when watch_items json is invalid', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()
    await waitFor(() => expect(screen.getByLabelText('Watch Items JSON')).toBeInTheDocument())
    fireEvent.change(screen.getByLabelText('Watch Items JSON'), {
      target: { value: '{invalid json' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(screen.getByText('watch_items JSON 格式无效')).toBeInTheDocument()
    })
    expect(api.updatePlan).not.toHaveBeenCalled()
  })

  it('saves edited watch item reason from structured editor', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '回流观察',
          fact_checks: [],
          judgement_checks: [],
        },
      ]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByLabelText('watch-item-reason-0')).toBeInTheDocument())
    fireEvent.change(screen.getByLabelText('watch-item-reason-0'), {
      target: { value: '更新后的结构化理由' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            reason: '更新后的结构化理由',
          }),
        ],
      }))
    })
  })

  it('adds a watch item from structured editor', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByRole('button', { name: '新增条目' })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '新增条目' }))
    expect(screen.getByLabelText('观察对象类型')).toHaveValue('stock')
    fireEvent.change(screen.getByLabelText('watch-item-code-0'), {
      target: { value: '002594.SZ' },
    })
    fireEvent.change(screen.getByLabelText('watch-item-name-0'), {
      target: { value: '比亚迪' },
    })
    fireEvent.change(screen.getByLabelText('watch-item-reason-0'), {
      target: { value: '趋势观察' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            subject_type: 'stock',
            subject_code: '002594.SZ',
            subject_name: '比亚迪',
            reason: '趋势观察',
          }),
        ],
      }))
    })
  })

  it('reorders watch items and updates priority', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '回流观察',
          priority: 1,
          fact_checks: [],
          judgement_checks: [],
        },
        {
          subject_code: '002594.SZ',
          subject_name: '比亚迪',
          reason: '趋势观察',
          priority: 2,
          fact_checks: [],
          judgement_checks: [],
        },
      ]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByLabelText('watch-item-move-up-1')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('watch-item-move-up-1'))
    fireEvent.change(screen.getByLabelText('watch-item-priority-0'), {
      target: { value: '5' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            subject_code: '002594.SZ',
            priority: 5,
          }),
          expect.objectContaining({
            subject_code: '300750.SZ',
          }),
        ],
      }))
    })
  })

  it('adds and edits a fact check from structured editor', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '回流观察',
          fact_checks: [],
          judgement_checks: [],
        },
      ]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByRole('button', { name: '新增检查项' })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '新增检查项' }))
    fireEvent.change(screen.getByLabelText('fact-check-type-0-0'), {
      target: { value: 'ret_1d_gte' },
    })
    fireEvent.change(screen.getByLabelText('fact-check-label-0-0'), {
      target: { value: '单日涨幅不低于2%' },
    })
    fireEvent.change(screen.getByLabelText('fact-check-0-0-value'), {
      target: { value: '2' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            fact_checks: [
              expect.objectContaining({
                check_type: 'ret_1d_gte',
                label: '单日涨幅不低于2%',
                params: expect.objectContaining({ value: 2 }),
              }),
            ],
          }),
        ],
      }))
    })
  })

  it('reorders fact checks and updates fact check priority', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '回流观察',
          fact_checks: [
            { check_type: 'ret_1d_gte', label: '单日涨幅', params: { ts_code: '300750.SZ', value: 2 }, priority: 1 },
            { check_type: 'ret_5d_gte', label: '五日涨幅', params: { ts_code: '300750.SZ', value: 5 }, priority: 2 },
          ],
          judgement_checks: [],
        },
      ]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByLabelText('fact-check-move-up-0-1')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('fact-check-move-up-0-1'))
    fireEvent.change(screen.getByLabelText('fact-check-priority-0-0'), {
      target: { value: '9' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            fact_checks: [
              expect.objectContaining({
                check_type: 'ret_5d_gte',
                priority: 9,
              }),
              expect.objectContaining({
                check_type: 'ret_1d_gte',
              }),
            ],
          }),
        ],
      }))
    })
  })

  it('adds and edits a judgement check from structured editor', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '回流观察',
          fact_checks: [],
          judgement_checks: [],
        },
      ]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByRole('button', { name: '新增判断项' })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '新增判断项' }))
    fireEvent.change(screen.getByLabelText('judgement-check-template-0-0'), {
      target: { value: '是否具备带动性' },
    })
    fireEvent.change(screen.getByLabelText('judgement-check-notes-0-0'), {
      target: { value: '结合板块反馈人工确认' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            judgement_checks: [
              expect.objectContaining({
                label: '是否具备带动性',
                notes: '结合板块反馈人工确认',
              }),
            ],
          }),
        ],
      }))
    })
  })

  it('shows type-specific fact check params for sector checks', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '回流观察',
          fact_checks: [],
          judgement_checks: [],
        },
      ]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByRole('button', { name: '新增检查项' })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '新增检查项' }))
    fireEvent.change(screen.getByLabelText('fact-check-type-0-0'), {
      target: { value: 'sector_limit_up_count_gte' },
    })
    fireEvent.change(screen.getByLabelText('fact-check-0-0-sector_name'), {
      target: { value: '机器人' },
    })
    fireEvent.change(screen.getByLabelText('fact-check-0-0-value'), {
      target: { value: '3' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            fact_checks: [
              expect.objectContaining({
                check_type: 'sector_limit_up_count_gte',
                params: expect.objectContaining({
                  sector_name: '机器人',
                  value: 3,
                }),
              }),
            ],
          }),
        ],
      }))
    })
  })

  it('adds trigger and invalidation conditions from structured editor', async () => {
    vi.mocked(api.createPlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.updatePlanDraft).mockResolvedValue(mockDraft)
    vi.mocked(api.confirmPlan).mockResolvedValue({
      ...mockPlan,
      watch_items_json: JSON.stringify([
        {
          subject_code: '300750.SZ',
          subject_name: '宁德时代',
          reason: '回流观察',
          fact_checks: [],
          judgement_checks: [],
          trigger_conditions: [],
          invalidations: [],
        },
      ]),
    })
    vi.mocked(api.updatePlan).mockResolvedValue(mockPlan)
    vi.mocked(api.getPlanDiagnostics).mockResolvedValue(mockDiagnostics)

    renderPage()

    await confirmGeneratedDraft()

    await waitFor(() => expect(screen.getByRole('button', { name: '新增触发条件' })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '新增触发条件' }))
    fireEvent.change(screen.getByLabelText('trigger-condition-0-0'), {
      target: { value: '站稳20日线后放量' },
    })
    fireEvent.click(screen.getByRole('button', { name: '新增失效条件' }))
    fireEvent.change(screen.getByLabelText('invalidation-0-0'), {
      target: { value: '跌破昨日低点' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存计划' }))

    await waitFor(() => {
      expect(api.updatePlan).toHaveBeenCalledWith('plan_test1', expect.objectContaining({
        watch_items: [
          expect.objectContaining({
            trigger_conditions: ['站稳20日线后放量'],
            invalidations: ['跌破昨日低点'],
          }),
        ],
      }))
    })
  })

  it.each([
    '{invalid', '{}', '[null]',
    '[{"subject_type":{"key":"sector"}}]',
    '[{"fact_checks":[null]}]',
    '[{"judgement_checks":[42]}]',
    '[{"trigger_conditions":[{"label":"原条件"}]}]',
    '[{"invalidations":[{}]}]',
  ])('protects unreadable saved watch items (%s)', async (source) => {
    await openSavedPlan(source)
    expect(screen.getByRole('alert')).toHaveTextContent('无法读取观察清单')
    expect(screen.queryByRole('button', { name: '保存计划' })).not.toBeInTheDocument()
    expect(screen.getByText('进入复盘 →')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '4. 复盘' }))
    expect(screen.getByRole('button', { name: '提交复盘' })).toBeEnabled()
    expect(api.reviewPlan).not.toHaveBeenCalled()
    expect(api.updatePlan).not.toHaveBeenCalled()
  })
})
