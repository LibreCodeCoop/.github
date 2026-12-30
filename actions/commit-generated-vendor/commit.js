// SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

'use strict'

const fs = require('node:fs')
const path = require('node:path')
const {execFileSync} = require('node:child_process')

const SHA = /^[0-9a-f]{40}$/
const TREE_BATCH_BYTES = 5 * 1024 * 1024
const MAX_ATTEMPTS = 5

// GitHub limits how fast an App creates content and says when to try again.
function retryDelay(error, attempt) {
  const headers = error.response?.headers || {}
  const limited = error.status === 429 || (error.status === 403 &&
    (headers['retry-after'] || /secondary rate limit/i.test(error.message || '')))
  if (!limited || attempt >= MAX_ATTEMPTS) return null
  const seconds = Number(headers['retry-after'])
  return (Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds, 300) : 60) * 1000
}

async function withRetry(request, {core, sleep}) {
  for (let attempt = 1; ; attempt += 1) {
    try {
      return await request()
    } catch (error) {
      const delay = retryDelay(error, attempt)
      if (delay === null) throw error
      core.info?.('GitHub asked to slow down; retrying in ' + delay / 1000 + ' seconds')
      await sleep(delay)
    }
  }
}

function changedPaths(root) {
  const git = args => execFileSync('git', args, {cwd: root, encoding: 'utf8'})
    .split('\0').filter(Boolean)
  return [...new Set([
    ...git(['diff', '--name-only', '--no-renames', '-z', 'HEAD']),
    ...git(['ls-files', '--others', '--exclude-standard', '-z']),
  ])].sort()
}

function validatePaths(paths) {
  if (!Array.isArray(paths) || paths.length > 1000) {
    throw new Error('Unexpected number of generated vendor paths')
  }
  for (const filename of paths) {
    if (typeof filename !== 'string' ||
        !/^composer\/[a-zA-Z0-9_.\/-]+$/.test(filename) ||
        filename.split('/').some(part => part === '.' || part === '..')) {
      throw new Error('Unexpected change outside scoped vendor files: ' + filename)
    }
  }
}

async function commitGeneratedVendor({
  github, context, core, env, root = process.cwd(),
  changed = changedPaths, fsApi = fs,
  sleep = delay => new Promise(resolve => setTimeout(resolve, delay)),
}) {
  const retry = request => withRetry(request, {core, sleep})
  const owner = context.repo.owner
  const repo = context.repo.repo
  const expected = env.SOURCE_HEAD
  const branch = env.HEAD_REF
  const name = env.SIGNER_NAME
  const email = env.SIGNER_EMAIL
  if (!SHA.test(expected || '') ||
      !/^[a-zA-Z0-9_.-]+(?:\/[a-zA-Z0-9_.-]+)*$/.test(branch || '') ||
      !name || /[\r\n<>]/.test(name) ||
      !email || /[\r\n<>\s]/.test(email)) {
    throw new Error('Missing source revision or trusted GitHub App signer')
  }
  const {data: pr} = await github.rest.pulls.get({
    owner, repo, pull_number: context.issue.number,
  })
  if (pr.state !== 'open' || pr.head.repo?.full_name !== owner + '/' + repo ||
      pr.head.ref !== branch || pr.head.sha !== expected ||
      !/^(main|stable\d+)$/.test(pr.base.ref)) {
    throw new Error('The source pull request changed or is not authorized for regeneration')
  }
  const filenames = changed(root)
  validatePaths(filenames)
  if (filenames.length === 0) {
    core.setOutput?.('changed', 'false')
    core.setOutput?.('commit_sha', '')
    core.notice('Scoped vendor files already match the dependency lockfile')
    return
  }

  const {data: base} = await github.rest.git.getCommit({
    owner, repo, commit_sha: expected,
  })
  // Text goes inline in the tree, so hundreds of files need only a few requests.
  let treeSha = base.tree.sha
  let tree = []
  let treeBytes = 0
  const flush = async () => {
    if (tree.length === 0) return
    const {data} = await retry(() => github.rest.git.createTree({
      owner, repo, base_tree: treeSha, tree,
    }))
    treeSha = data.sha
    tree = []
    treeBytes = 0
  }
  for (const filename of filenames) {
    const absolute = path.join(root, filename)
    let stat
    try {
      stat = fsApi.lstatSync(absolute)
    } catch (err) {
      if (err.code !== 'ENOENT') throw err
      tree.push({path: filename, mode: '100644', type: 'blob', sha: null})
      continue
    }
    if (!stat.isFile() && !stat.isSymbolicLink()) {
      throw new Error('Unsupported file type: ' + filename)
    }
    const mode = stat.isSymbolicLink() ? '120000' :
      (stat.mode & 0o111 ? '100755' : '100644')
    const content = stat.isSymbolicLink() ?
      Buffer.from(fsApi.readlinkSync(absolute)) : fsApi.readFileSync(absolute)
    if (content.length > 40 * 1024 * 1024) {
      throw new Error('Generated vendor file exceeds GitHub blob limit')
    }
    const text = content.toString('utf8')
    if (content.length <= TREE_BATCH_BYTES && Buffer.from(text, 'utf8').equals(content)) {
      if (treeBytes + content.length > TREE_BATCH_BYTES) await flush()
      tree.push({path: filename, mode, type: 'blob', content: text})
      treeBytes += content.length
      continue
    }
    const {data: blob} = await retry(() => github.rest.git.createBlob({
      owner, repo, content: content.toString('base64'), encoding: 'base64',
    }))
    tree.push({path: filename, mode, type: 'blob', sha: blob.sha})
  }
  await flush()
  const message = 'chore(autoloader): Regenerate scoped dependencies\n\n' +
    'Signed-off-by: ' + name + ' <' + email + '>'
  const {data: commit} = await github.rest.git.createCommit({
    owner, repo, tree: treeSha, parents: [expected], message,
  })
  // A GitHub App token may produce a platform committer distinct from the bot
  // author. Require a verified signature and an author matching the DCO trailer.
  const verification = commit.verification || {}
  const authorMatches = commit.author?.name === name && commit.author?.email === email
  core.info?.('Generated commit verification: verified=' +
    (verification.verified === true) + ', reason=' + (verification.reason || 'unknown') +
    ', authorMatchesDCO=' + authorMatches)
  if (verification.verified !== true) {
    throw new Error('GitHub did not verify the signed vendor commit (reason: ' +
      (verification.reason || 'unknown') + '). The branch was not updated.')
  }
  if (!authorMatches) {
    throw new Error('Verified vendor commit author does not match the expected DCO signer. The branch was not updated.')
  }
  const {data: current} = await github.rest.pulls.get({
    owner, repo, pull_number: context.issue.number,
  })
  if (current.head.sha !== expected) {
    throw new Error('Pull request changed while generating vendor files')
  }
  await github.rest.git.updateRef({
    owner, repo, ref: 'heads/' + branch, sha: commit.sha, force: false,
  })
  core.setOutput?.('changed', 'true')
  core.setOutput?.('commit_sha', commit.sha)
  core.notice('Pushed verified scoped vendor commit: ' + commit.sha)
}

module.exports = {commitGeneratedVendor, changedPaths, validatePaths}
