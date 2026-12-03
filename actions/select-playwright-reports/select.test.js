// SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { selectLatestReports, selectReports } = require('./select.js')

const job = (shard, attempt) => ({ name: 'Playwright tests ' + shard + ' / 2', run_attempt: attempt })
const artifact = (shard, attempt, id, expired = false) => ({
  name: 'blob-report-' + shard + '-attempt-' + attempt, id, expired,
})
const jobs = [job(2, 2), job(2, 1), job(1, 1)]
const artifacts = [artifact(1, 1, 101), artifact(2, 1, 102), artifact(2, 2, 202)]

test('partial rerun retains the earlier successful shard and selects the rerun shard', () => {
  assert.deepEqual(selectLatestReports(jobs, artifacts), { ids: [101, 202], warnings: [] })
})

test('merge-only rerun retains the latest reports of both earlier shards', () => {
  assert.deepEqual(selectLatestReports(jobs.slice(1), artifacts), { ids: [101, 102], warnings: [] })
})

test('missing rerun report does not select a stale artifact', () => {
  assert.deepEqual(selectLatestReports(jobs, artifacts.slice(0, 2)), {
    ids: [101], warnings: ['Missing report for shard 2, attempt 2'],
  })
})

test('expired report is ignored even if the previous attempt is available', () => {
  assert.deepEqual(selectLatestReports(jobs, [...artifacts.slice(0, 2), artifact(2, 2, 202, true)]), {
    ids: [101], warnings: ['Missing report for shard 2, attempt 2'],
  })
})

test('unrelated jobs and artifacts are ignored', () => {
  assert.deepEqual(selectLatestReports([{ name: 'Playwright setup' }], [
    { name: 'html-report--attempt-2', id: 303, expired: false },
  ]), { ids: [], warnings: ['No Playwright shard jobs found'] })
})

test('no available reports produces warnings without artifact IDs', () => {
  assert.deepEqual(selectLatestReports(jobs, []), {
    ids: [], warnings: ['Missing report for shard 1, attempt 1', 'Missing report for shard 2, attempt 2'],
  })
})

test('invalid attempt and ambiguous artifact fail rather than selecting an unverified report', () => {
  assert.throws(() => selectLatestReports([job(1, undefined)], artifacts), /Invalid Playwright shard or attempt/)
  assert.throws(() => selectLatestReports(jobs, [...artifacts, artifact(2, 2, 203)]), /Invalid or ambiguous/)
})

test('action uses paginated reads restricted to the current workflow run and emits artifact IDs', async () => {
  const calls = []
  const warnings = []
  const outputs = []
  const github = {
    rest: { actions: { listJobsForWorkflowRun: 'jobs', listWorkflowRunArtifacts: 'artifacts' } },
    paginate: async (method, params) => {
      calls.push([method, params])
      return method === 'jobs' ? jobs : artifacts
    },
  }
  await selectReports({
    github,
    context: { repo: { owner: 'org', repo: 'app' }, runId: 123 },
    core: { warning: warning => warnings.push(warning), setOutput: (name, value) => outputs.push([name, value]) },
  })
  const run = { owner: 'org', repo: 'app', run_id: 123, per_page: 100 }
  assert.deepEqual(calls, [['jobs', { ...run, filter: 'all' }], ['artifacts', run]])
  assert.deepEqual(warnings, [])
  assert.deepEqual(outputs, [['artifact-ids', '101,202']])
})

test('API failure is propagated and does not emit IDs', async () => {
  const github = {
    rest: { actions: { listJobsForWorkflowRun: 'jobs' } },
    paginate: async () => { throw new Error('GitHub API unavailable') },
  }
  await assert.rejects(selectReports({
    github,
    context: { repo: { owner: 'org', repo: 'app' }, runId: 123 },
    core: { setOutput: () => assert.fail('unexpected output') },
  }), /GitHub API unavailable/)
})
