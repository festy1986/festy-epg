'use strict'

// TV Guide synopsis-location diagnostic.
// Reads the original scraper's resource-map.json + captured response bodies,
// then queries each unique TV Guide show/season folder once and searches its
// episode records for the exact programme ID and a longer description.
// Diagnostic only: it never edits or publishes a guide.

const fs = require('node:fs')
const path = require('node:path')
const zlib = require('node:zlib')
const crypto = require('node:crypto')

const ROOT = path.resolve(process.env.DIAGNOSTIC_ROOT || 'diagnostic-output')
const NETWORK = path.join(ROOT, 'network')
const BASELINES = path.join(ROOT, 'baselines')
const RESOURCE_MAP = path.join(ROOT, 'reports', 'resource-map.json')
const DISCOVERED = path.join(ROOT, 'discovered-resources')
const REPORTS = path.join(ROOT, 'reports')
const API_KEY = process.env.TVGUIDE_DIAG_API_KEY || ''
const CONCURRENCY = 4
const TIMEOUT_MS = 30000
const USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36'

for (const dir of [DISCOVERED, REPORTS]) fs.mkdirSync(dir, { recursive: true })

function norm(value) {
  return String(value ?? '').replace(/<[^>]*>/g, ' ')
    .replace(/&amp;/gi, '&').replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'").replace(/&lt;/gi, '<').replace(/&gt;/gi, '>')
    .replace(/&#(\d+);/g, (_, n) => String.fromCharCode(Number(n)))
    .replace(/&#x([\da-f]+);/gi, (_, n) => String.fromCharCode(parseInt(n, 16)))
    .replace(/\s+/g, ' ').trim()
}
function id(value) {
  const s = String(value ?? '').trim()
  return !s || s === '0' || s === 'null' ? '' : s
}
function parseJson(text) { try { return JSON.parse(text) } catch { return null } }
function decodeBody(file) {
  let b = fs.readFileSync(file)
  if (b.length > 2 && b[0] === 0x1f && b[1] === 0x8b) b = zlib.gunzipSync(b)
  return b.toString('utf8')
}
function readBaselines() {
  if (!fs.existsSync(BASELINES)) throw new Error(`Missing ${BASELINES}`)
  const out = []
  for (const file of fs.readdirSync(BASELINES).filter(x => x.endsWith('.json'))) {
    const value = JSON.parse(fs.readFileSync(path.join(BASELINES, file), 'utf8'))
    if (Array.isArray(value)) out.push(...value)
    else if (Array.isArray(value.programmes)) out.push(...value.programmes)
    else if (Array.isArray(value.programs)) out.push(...value.programs)
    else out.push(value)
  }
  return out.flat(Infinity).filter(Boolean)
}

// IMPORTANT: the prior diagnostic incorrectly expected one metadata JSON per
// response in network/. The actual capture maps all response bodies in
// reports/resource-map.json. Read that map directly.
function readCapturedResources() {
  if (!fs.existsSync(RESOURCE_MAP)) throw new Error(`Missing capture map: ${RESOURCE_MAP}`)
  const map = JSON.parse(fs.readFileSync(RESOURCE_MAP, 'utf8'))
  const resources = []
  for (const entry of map.resources || []) {
    if (!entry.bodyFile) continue
    const bodyPath = path.join(NETWORK, entry.bodyFile)
    if (!fs.existsSync(bodyPath)) continue
    try {
      const body = decodeBody(bodyPath)
      resources.push({
        url: entry.url || '', status: entry.status || null,
        body, json: parseJson(body), source: 'original-scrape',
        file: path.relative(ROOT, bodyPath)
      })
    } catch (e) {
      console.log(`[CAPTURE READ ERROR] ${entry.bodyFile}: ${e.message}`)
    }
  }
  return resources
}

function walk(value, fn, pointer = '$', ancestors = []) {
  if (!value || typeof value !== 'object') return
  fn(value, pointer, ancestors)
  if (Array.isArray(value)) value.forEach((v, i) => walk(v, fn, `${pointer}[${i}]`, [...ancestors, value]))
  else for (const [k, v] of Object.entries(value)) if (v && typeof v === 'object') walk(v, fn, `${pointer}.${k}`, [...ancestors, value])
}
function programmeInfo(p) {
  const d = p.details || p.item || p
  return {
    channel: p.channel || p.channelName || '',
    title: norm(p.title || p.name || d.title || d.name || ''),
    baseline: norm(p.baselineSynopsis || p.description || p.synopsis || d.description || ''),
    programmeId: id(d.programId || d.id || p.item?.programId),
    episodeId: id(d.episodeId || d.id || p.item?.programId),
    showId: id(d.mcoId || d.showId || d.seriesId || d.parentId),
    seasonId: id(d.seasonId),
    seasonNumber: id(d.seasonNumber || d.season),
    episodeNumber: id(d.episodeNumber || d.episode),
    episodeTitle: norm(d.episodeTitle || d.subtitle || d.subTitle || '')
  }
}
function truncated(s) {
  return !!s && (s.length >= 180 && !/[.!?]["')\]]?$/.test(s) || /(?:\.{3}|…)\s*$/.test(s))
}
function identityValues(obj) {
  const vals = new Set()
  walk(obj, o => {
    for (const [k, v] of Object.entries(o)) {
      if ((/^(id|programId|episodeId|mcoId|parentId|showId|seriesId|seasonId|contentId|entityId|objectId)$/i).test(k)) {
        const x = id(v); if (x) vals.add(x)
      }
    }
  })
  return vals
}
function descriptionFields(resource) {
  const out = []
  if (!resource.json) return out
  walk(resource.json, (obj, ptr) => {
    for (const [key, value] of Object.entries(obj)) {
      if (typeof value === 'string' && value.trim() && /^(description|synopsis|summary|plot|longDescription|fullDescription|episodeDescription|programDescription)$/i.test(key)) {
        out.push({ path: `${ptr}.${key}`, raw: value, normalized: norm(value), parent: obj })
      }
    }
  })
  return out
}

function buildResourceIdIndex(resources) {
  const byId = new Map()
  let objects = 0
  for (let i = 0; i < resources.length; i++) {
    const resource = resources[i]
    if (!resource.json) continue
    walk(resource.json, obj => {
      objects++
      for (const [key, value] of Object.entries(obj)) {
        if (!/^(id|programId|episodeId|mcoId|parentId|showId|seriesId|seasonId|contentId|entityId|objectId)$/i.test(key)) continue
        const valueId = id(value)
        if (!valueId) continue
        if (!byId.has(valueId)) byId.set(valueId, new Set())
        byId.get(valueId).add(i)
      }
    })
  }
  return { byId, objects }
}
function relatedResourceIndexes(program, index) {
  const p = programmeInfo(program)
  const wanted = [p.episodeId, p.programmeId, p.showId, p.seasonId].filter(Boolean)
  const found = new Set()
  for (const value of wanted) for (const i of index.byId.get(value) || []) found.add(i)
  return [...found]
}
function matchFullSynopsis(program, resource, field) {
  const p = programmeInfo(program)
  if (!p.baseline || !field.normalized || field.normalized.length <= p.baseline.length) return null
  if (!field.normalized.includes(p.baseline)) return null
  const parentIds = identityValues(field.parent)
  const exactEpisode = [p.episodeId, p.programmeId].filter(Boolean).some(x => parentIds.has(x))
  const relatedResource = [p.episodeId, p.programmeId, p.showId].filter(Boolean).some(x =>
    resource.url.includes(x) || (resource.body || '').includes(`"${x}"`))
  if (!exactEpisode && !relatedResource) return null
  return {
    fullSynopsis: field.raw, normalizedSynopsis: field.normalized,
    fieldPath: field.path, resourceUrl: resource.url,
    savedResponse: resource.file || null,
    exactEpisodeIdInContainingObject: exactEpisode,
    synopsisLength: field.normalized.length,
    baselineLength: p.baseline.length
  }
}
function addKey(raw) {
  const u = new URL(raw)
  if (API_KEY && !u.searchParams.has('apiKey')) u.searchParams.set('apiKey', API_KEY)
  return u.href
}
function seasonFolderUrl(showId, seasonNumber) {
  const u = new URL(`https://backend.tvguide.com/shows/tvguide/${encodeURIComponent(showId)}/seasons/${encodeURIComponent(seasonNumber)}/web`)
  u.searchParams.set('componentName', 'tv-object-episodes')
  u.searchParams.set('componentDisplayName', 'TV Object Episodes')
  u.searchParams.set('componentType', 'TvObjectEpisodes')
  u.searchParams.set('episodeDetails', 'true')
  return addKey(u.href)
}
async function fetchTvGuide(url) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS)
  try {
    const response = await fetch(url, {
      redirect: 'follow', signal: controller.signal,
      headers: { 'User-Agent': USER_AGENT, Referer: 'https://www.tvguide.com/', Accept: 'application/json,text/html,*/*' }
    })
    const body = await response.text()
    const resource = { url: response.url || url, status: response.status, body, json: parseJson(body), source: 'show-season-folder' }
    const digest = crypto.createHash('sha256').update(url).digest('hex').slice(0, 20)
    const bodyName = `${digest}.body`
    fs.writeFileSync(path.join(DISCOVERED, bodyName), body)
    resource.file = path.relative(ROOT, path.join(DISCOVERED, bodyName))
    return resource
  } finally { clearTimeout(timer) }
}

async function pool(items, limit, worker) {
  const out = new Array(items.length)
  let next = 0
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (true) { const i = next++; if (i >= items.length) return; out[i] = await worker(items[i], i) }
  }))
  return out
}

async function main() {
  console.log('Loading programme baselines...')
  const baselines = readBaselines()
  const candidates = baselines.filter(p => truncated(programmeInfo(p).baseline))
  console.log(`Baselines loaded: ${baselines.length}; truncated synopsis candidates: ${candidates.length}`)

  console.log('Loading captured TV Guide responses through reports/resource-map.json...')
  const captured = readCapturedResources()
  console.log(`Captured response bodies successfully loaded: ${captured.length}`)
  if (!captured.length) throw new Error('No captured response bodies loaded; check resource-map.json and network body files.')

  // Build one global ID-to-resource index. Each episode then searches only
  // resources containing its episode/show/season IDs, never all 10,920 files.
  console.log('Indexing captured TV Guide resources by programme/show/season IDs...')
  const resourceIndex = buildResourceIdIndex(captured)
  console.log(`JSON objects indexed: ${resourceIndex.objects}; distinct IDs: ${resourceIndex.byId.size}`)

  // First inspect only ID-related captures, without any network requests.
  const resultByBaseline = new Map()
  const relatedCounts = new Map()
  for (const p of candidates) {
    const matches = []
    const indexes = relatedResourceIndexes(p, resourceIndex)
    relatedCounts.set(p.id || `${programmeInfo(p).programmeId}|${programmeInfo(p).channel}`, indexes.length)
    for (const resourceIndexNumber of indexes) {
      const resource = captured[resourceIndexNumber]
      for (const field of descriptionFields(resource)) {
        const match = matchFullSynopsis(p, resource, field)
        if (match) matches.push(match)
      }
    }
    resultByBaseline.set(p.id || `${programmeInfo(p).programmeId}|${programmeInfo(p).channel}`, matches)
  }
  const alreadyFound = [...resultByBaseline.values()].filter(x => x.length).length
  console.log(`Full synopses found in existing captures: ${alreadyFound}`)

  // One request per unique show-ID + season-number folder, not one request per
  // airing/episode and not a crawl of all 10,000+ original responses.
  const folders = new Map()
  for (const p of candidates) {
    const x = programmeInfo(p)
    if (!x.showId || !x.seasonNumber) continue
    const key = `${x.showId}|${x.seasonNumber}`
    if (!folders.has(key)) folders.set(key, { showId: x.showId, seasonNumber: x.seasonNumber, programmes: [] })
    folders.get(key).programmes.push(p)
  }
  const folderList = [...folders.values()]
  console.log(`Unique TV Guide show/season folders to inspect: ${folderList.length}`)

  const folderResults = await pool(folderList, CONCURRENCY, async folder => {
    const url = seasonFolderUrl(folder.showId, folder.seasonNumber)
    try {
      const resource = await fetchTvGuide(url)
      console.log(`[SEASON FOLDER] show=${folder.showId} season=${folder.seasonNumber} HTTP=${resource.status}`)
      return { ...folder, resource, error: null }
    } catch (e) {
      console.log(`[SEASON FOLDER ERROR] show=${folder.showId} season=${folder.seasonNumber}: ${e.message}`)
      return { ...folder, resource: null, error: e.message }
    }
  })

  // Match episode IDs inside the returned season records, then require the
  // longer synopsis to contain the entire original baseline text.
  const finalResults = []
  for (const p of candidates) {
    const x = programmeInfo(p)
    const key = `${x.showId}|${x.seasonNumber}`
    const folder = folderResults.find(f => `${f.showId}|${f.seasonNumber}` === key)
    const matches = [...(resultByBaseline.get(p.id || `${x.programmeId}|${x.channel}`) || [])]
    if (folder?.resource) {
      for (const field of descriptionFields(folder.resource)) {
        const parentIds = identityValues(field.parent)
        const exact = [x.episodeId, x.programmeId].filter(Boolean).some(v => parentIds.has(v))
        if (!exact) continue
        const match = matchFullSynopsis(p, folder.resource, field)
        if (match) matches.push(match)
      }
    }
    matches.sort((a, b) => b.synopsisLength - a.synopsisLength)
    finalResults.push({
      channel: x.channel, title: x.title, programmeId: x.programmeId,
      episodeId: x.episodeId, showId: x.showId, seasonId: x.seasonId,
      seasonNumber: x.seasonNumber, episodeNumber: x.episodeNumber,
      episodeTitle: x.episodeTitle, baselineSynopsis: x.baseline,
      originalIdRelatedResourcesSearched: relatedCounts.get(p.id || `${x.programmeId}|${x.channel}`) || 0,
      status: matches.length ? 'FULL SYNOPSIS LOCATED' : folder?.error ? 'SEASON FOLDER REQUEST FAILED' : 'NOT FOUND IN THIS SHOW/SEASON RESOURCE',
      matches
    })
  }

  const report = {
    generatedAt: new Date().toISOString(),
    purpose: 'Locate the TV Guide resource and exact field containing the full synopsis for each truncated episode.',
    scope: { source: 'Original TV Guide captures plus TV Guide show/season folder endpoints', externalProviders: false, productionGuideModified: false },
    totals: {
      baselineProgrammes: baselines.length,
      truncatedCandidates: candidates.length,
      capturedBodiesLoaded: captured.length,
      capturedJsonObjectsIndexed: resourceIndex.objects,
      distinctCapturedIdsIndexed: resourceIndex.byId.size,
      fullSynopsesFoundInOriginalCaptures: alreadyFound,
      uniqueShowSeasonFoldersRequested: folderList.length,
      showSeasonFolderRequestsSucceeded: folderResults.filter(x => x.resource?.status >= 200 && x.resource.status < 300).length,
      fullSynopsesLocated: finalResults.filter(x => x.matches.length).length,
      unresolved: finalResults.filter(x => !x.matches.length).length
    },
    showSeasonFolders: folderResults.map(f => ({ showId: f.showId, seasonNumber: f.seasonNumber, requestedUrl: f.resource?.url || seasonFolderUrl(f.showId, f.seasonNumber), httpStatus: f.resource?.status || null, savedResponse: f.resource?.file || null, error: f.error })),
    programmes: finalResults
  }
  fs.writeFileSync(path.join(REPORTS, 'synopsis-location-report.json'), JSON.stringify(report, null, 2))

  const md = ['# TV Guide Synopsis Location Report', '', `Generated: ${report.generatedAt}`, '',
    `- Original programme baselines: ${report.totals.baselineProgrammes}`,
    `- Truncated episodes: ${report.totals.truncatedCandidates}`,
    `- Captured response bodies loaded: ${report.totals.capturedBodiesLoaded}`,
    `- JSON objects indexed: ${report.totals.capturedJsonObjectsIndexed}`,
    `- Unique captured IDs indexed: ${report.totals.distinctCapturedIdsIndexed}`,
    `- Unique show/season folders queried: ${report.totals.uniqueShowSeasonFoldersRequested}`,
    `- Complete synopses located: ${report.totals.fullSynopsesLocated}`,
    `- Unresolved: ${report.totals.unresolved}`, '']
  for (const p of finalResults) {
    md.push(`## ${p.channel} — ${p.title}`, '', `- Status: ${p.status}`, `- Programme/Episode ID: ${p.episodeId || p.programmeId || 'missing'}`, `- Show ID: ${p.showId || 'missing'}`, `- Season: ${p.seasonNumber || 'missing'}`, `- Original ID-related resources searched: ${p.originalIdRelatedResourcesSearched}`, '')
    for (const m of p.matches) md.push(`### Full synopsis located`, '', `- Resource URL: ${m.resourceUrl}`, `- Exact JSON field: \`${m.fieldPath}\``, `- Exact episode ID in containing object: ${m.exactEpisodeIdInContainingObject}`, `- Saved response: ${m.savedResponse || 'not saved'}`, '', m.fullSynopsis, '')
    md.push('---', '')
  }
  fs.writeFileSync(path.join(REPORTS, 'synopsis-location-report.md'), md.join('\n'))
  console.log('')
  console.log('=== TV GUIDE SYNOPSIS LOCATION COMPLETE ===')
  console.log(JSON.stringify(report.totals, null, 2))
}

main().catch(error => { console.error(error); process.exit(1) })
