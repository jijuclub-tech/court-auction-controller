'use strict'

const { randomUUID } = require('node:crypto')

function createHumanCallClient(origin, name, token) {
  const base = new URL(origin)
  if (base.protocol !== 'https:' || base.username || base.password ||
      base.pathname !== '/' || base.search || base.hash || !name || !token) {
    throw new Error('HTTPS controller origin and collector identity are required')
  }

  async function request(path, body) {
    const url = new URL('/api/collector/human-calls' + path, base)
    const headers = { 'X-Collector-Token': token, Accept: 'application/json' }
    const options = { headers, redirect: 'error', signal: AbortSignal.timeout(10000) }
    if (body) {
      options.method = 'POST'
      headers['Content-Type'] = 'application/json'
      options.body = JSON.stringify({ ...body, name })
    } else {
      url.searchParams.set('name', name)
    }
    const response = await fetch(url, options)
    const result = await response.json()
    if (!response.ok) {
      throw Object.assign(new Error(result.error || 'Human call request failed'), {
        status: response.status, call: result,
      })
    }
    return result
  }

  return {
    newCallId: randomUUID,
    submit: (call) => request('', call),
    status: (id) => request('/' + encodeURIComponent(id)),
    claim: (id, screenId) => request('/' + encodeURIComponent(id) + '/claim', { screen_id: screenId }),
    receipt: (id, screenId, result) => request('/' + encodeURIComponent(id) + '/receipt',
      { screen_id: screenId, result }),
  }
}

module.exports = { createHumanCallClient }
