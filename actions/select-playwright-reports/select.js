// SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

'use strict'

// Match the matrix job and artifact names defined in the Playwright template.
// A missing report from a rerun is not a reason to substitute its older report.
function selectLatestReports(jobs, artifacts) {
  const latest = new Map()
  for (const job of jobs) {
    const match = /^Playwright tests ([1-9]\d*) \/ ([1-9]\d*)$/.exec(job.name)
    if (!match) continue
    const shard = Number(match[1])
    const attempt = job.run_attempt
    if (!Number.isSafeInteger(shard) || shard > Number(match[2]) ||
        !Number.isSafeInteger(attempt) || attempt < 1) {
      throw new Error('Invalid Playwright shard or attempt')
    }
    if (attempt > (latest.get(shard) ?? 0)) latest.set(shard, attempt)
  }

  const byName = new Map()
  for (const artifact of artifacts) {
    if (artifact.expired || !/^blob-report-[1-9]\d*-attempt-[1-9]\d*$/.test(artifact.name)) continue
    if (!Number.isSafeInteger(artifact.id) || artifact.id < 1 || byName.has(artifact.name)) {
      throw new Error('Invalid or ambiguous Playwright report artifact')
    }
    byName.set(artifact.name, artifact.id)
  }
  const ids = []
  const warnings = []
  for (const [shard, attempt] of [...latest].sort(([a], [b]) => a - b)) {
    const id = byName.get('blob-report-' + shard + '-attempt-' + attempt)
    if (id === undefined) {
      warnings.push('Missing report for shard ' + shard + ', attempt ' + attempt)
    } else {
      ids.push(id)
    }
  }
  if (latest.size === 0) warnings.push('No Playwright shard jobs found')
  return { ids, warnings }
}

async function selectReports({ github, context, core }) {
  const run = { ...context.repo, run_id: context.runId, per_page: 100 }
  const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRun, { ...run, filter: 'all' })
  const artifacts = await github.paginate(github.rest.actions.listWorkflowRunArtifacts, run)
  const { ids, warnings } = selectLatestReports(jobs, artifacts)
  for (const warning of warnings) core.warning(warning)
  core.setOutput('artifact-ids', ids.join(','))
}

module.exports = { selectLatestReports, selectReports }
