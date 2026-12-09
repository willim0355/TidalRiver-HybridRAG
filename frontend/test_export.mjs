import {
  buildConversationBundle,
  bundleToMarkdown,
  bundleToQuestionsCsv,
} from './src/utils/exportConversations.js'

const sessions = [{
  id: 's1',
  title: '测试会话',
  createdAt: 1,
  updatedAt: 2,
  messages: [
    { id: 'u-1000000000000', role: 'user', content: '数据库有多少数据？', createdAt: 1 },
    {
      id: 'a-1000000000001',
      role: 'assistant',
      content: '共有 5988 个片段。',
      createdAt: 2,
      steps: [{
        id: 'terminal_call',
        stage: 'terminal',
        status: 'done',
        message: '执行统计',
        detail: { command: 'stats' },
      }],
      toolCalls: [{ tool: 'run_terminal', arguments: { args: ['stats'] } }],
      references: [],
      usedTerminal: true,
      citationValidation: { valid: true },
    },
  ],
}]

const bundle = buildConversationBundle(sessions)
const markdown = bundleToMarkdown(bundle)
const csv = bundleToQuestionsCsv(bundle)

if (bundle.sessions[0].exchanges[0].question.content !== '数据库有多少数据？') {
  throw new Error('JSON export lost the original question')
}
if (!markdown.includes('执行统计') || !markdown.includes('共有 5988 个片段')) {
  throw new Error('Markdown export is incomplete')
}
if (!csv.includes('数据库有多少数据？')) {
  throw new Error('CSV export is incomplete')
}

console.log('EXPORT_OK')
