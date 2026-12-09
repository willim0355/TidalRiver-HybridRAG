import { mergeProgressEvent } from './src/utils/progressEvents.js'

let steps = mergeProgressEvent([], {
  id: 'planning', stage: 'routing', status: 'running', message: '正在判断', detail: {},
})
steps = mergeProgressEvent(steps, {
  id: 'planning', stage: 'routing', status: 'done', message: '判断完成', detail: { route: 'document' },
})

if (steps.length !== 1) throw new Error(`expected one merged step, got ${steps.length}`)
if (steps[0].status !== 'done') throw new Error('running spinner was not completed')
if (steps[0].message !== '判断完成') throw new Error('completion message was not applied')

steps = mergeProgressEvent(steps, {
  id: 'retrieval', stage: 'retrieval', status: 'running', message: '正在检索', detail: {},
})
if (steps.length !== 2 || steps[1].status !== 'running') throw new Error('new stage was not appended')

steps = mergeProgressEvent(steps, {
  id: 'model_rerank_call', stage: 'model_call', status: 'running', message: '调用模型', detail: { model: 'x' },
})
steps = mergeProgressEvent(steps, {
  id: 'model_rerank_result', stage: 'model_result', status: 'done', message: '模型完成', detail: { score: 9 },
})
const modelStep = steps.find((step) => step.lifecycleKey === 'model_rerank')
if (!modelStep || modelStep.status !== 'done') throw new Error('call/result lifecycle was not merged')
if (modelStep.detail.model !== 'x' || modelStep.detail.score !== 9) throw new Error('call/result details were not preserved')

console.log('PROGRESS_EVENTS_OK')
