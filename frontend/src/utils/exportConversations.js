const TRACE_NOTE = '执行过程为系统公开的运行摘要、模型/工具调用和返回结果，不包含模型隐藏的内部思维链。'

function timestampOf(message, fallback) {
  if (message?.createdAt) return message.createdAt
  const match = String(message?.id || '').match(/^[ua]-(\d{10,})/)
  return match ? Number(match[1]) : fallback || null
}

function cleanStep(step) {
  const { eventKey, ...rest } = step || {}
  return rest
}

function buildExchanges(session) {
  const exchanges = []
  let pendingQuestion = null
  for (const message of session.messages || []) {
    if (message.role === 'user') {
      pendingQuestion = message
      continue
    }
    if (message.role !== 'assistant') continue
    const questionText = pendingQuestion?.content || message.question || ''
    exchanges.push({
      index: exchanges.length + 1,
      question: {
        id: pendingQuestion?.id || null,
        content: questionText,
        created_at: timestampOf(pendingQuestion, session.createdAt),
      },
      execution_trace: (message.steps || []).map(cleanStep),
      tool_calls: message.toolCalls || [],
      answer: {
        id: message.id,
        content: message.content || '',
        created_at: timestampOf(message, session.updatedAt),
        completed: !message.streaming,
        error: message.error || null,
        used_search: message.usedSearch ?? null,
        used_terminal: message.usedTerminal ?? null,
        sufficiency: message.sufficiency || null,
        citation_validation: message.citationValidation || null,
      },
      references: message.references || [],
      retrieval_debug: message.debug || null,
    })
    pendingQuestion = null
  }
  if (pendingQuestion) {
    exchanges.push({
      index: exchanges.length + 1,
      question: {
        id: pendingQuestion.id,
        content: pendingQuestion.content || '',
        created_at: timestampOf(pendingQuestion, session.createdAt),
      },
      execution_trace: [],
      tool_calls: [],
      answer: null,
      references: [],
      retrieval_debug: null,
    })
  }
  return exchanges
}

export function buildConversationBundle(sessions) {
  return {
    schema: 'paper-rag-conversation-export',
    schema_version: 1,
    exported_at: new Date().toISOString(),
    trace_note: TRACE_NOTE,
    sessions: (sessions || []).map((session) => ({
      id: session.id,
      title: session.title || '未命名会话',
      created_at: session.createdAt || null,
      updated_at: session.updatedAt || null,
      exchanges: buildExchanges(session),
    })),
  }
}

function formatDate(value) {
  if (!value) return '未知时间'
  return new Date(value).toLocaleString('zh-CN', { hour12: false })
}

function jsonBlock(value) {
  return `\n\`\`\`json\n${JSON.stringify(value, null, 2)}\n\`\`\`\n`
}

export function bundleToMarkdown(bundle) {
  const lines = [
    '# 论文检索 RAG 对话记录',
    '',
    `导出时间：${formatDate(bundle.exported_at)}`,
    '',
    `> ${bundle.trace_note}`,
    '',
  ]

  for (const session of bundle.sessions) {
    lines.push(`## ${session.title}`, '')
    lines.push(`- 创建时间：${formatDate(session.created_at)}`)
    lines.push(`- 更新时间：${formatDate(session.updated_at)}`)
    lines.push(`- 问答数量：${session.exchanges.length}`, '')

    for (const exchange of session.exchanges) {
      lines.push(`### 问题 ${exchange.index}`, '')
      lines.push(exchange.question.content || '（空问题）', '')
      lines.push('#### 执行过程', '')
      if (!exchange.execution_trace.length) {
        lines.push('无执行过程记录。', '')
      } else {
        exchange.execution_trace.forEach((step, index) => {
          lines.push(`${index + 1}. **${step.stage || step.id || '步骤'}** · ${step.status || 'unknown'} · ${step.message || ''}`)
          if (step.detail && Object.keys(step.detail).length) lines.push(jsonBlock(step.detail))
        })
      }

      lines.push('#### 工具调用', '')
      lines.push(exchange.tool_calls.length ? jsonBlock(exchange.tool_calls) : '无工具调用。', '')
      lines.push('#### 回答', '')
      lines.push(exchange.answer?.content || '（尚无回答）', '')

      if (exchange.answer) {
        lines.push('#### 回答元数据', '')
        lines.push(jsonBlock({
          used_search: exchange.answer.used_search,
          used_terminal: exchange.answer.used_terminal,
          sufficiency: exchange.answer.sufficiency,
          citation_validation: exchange.answer.citation_validation,
          error: exchange.answer.error,
        }))
      }

      lines.push('#### 引用来源', '')
      if (!exchange.references.length) {
        lines.push('无引用来源。', '')
      } else {
        for (const reference of exchange.references) {
          lines.push(`<details><summary>[${reference.index}] ${reference.doc_title || reference.source_file || '未命名来源'}</summary>`, '')
          lines.push(`章节：${reference.heading_path || '未标记'}`, '')
          lines.push(reference.text || reference.snippet || '', '')
          if (reference.evidence_sentences?.length) {
            lines.push('支撑句：', ...reference.evidence_sentences.map((sentence) => `- ${sentence}`), '')
          }
          lines.push('</details>', '')
        }
      }
    }
  }
  return lines.join('\n')
}

function csvCell(value) {
  return `"${String(value ?? '').replaceAll('"', '""')}"`
}

export function bundleToQuestionsCsv(bundle) {
  const rows = [['会话标题', '问题序号', '原始问题', '提问时间']]
  for (const session of bundle.sessions) {
    for (const exchange of session.exchanges) {
      rows.push([
        session.title,
        exchange.index,
        exchange.question.content,
        exchange.question.created_at ? new Date(exchange.question.created_at).toISOString() : '',
      ])
    }
  }
  return rows.map((row) => row.map(csvCell).join(',')).join('\r\n')
}

export function sessionExportStats(session) {
  const exchanges = buildExchanges(session)
  return {
    questions: exchanges.length,
    steps: exchanges.reduce((sum, exchange) => sum + exchange.execution_trace.length, 0),
    tools: exchanges.reduce((sum, exchange) => sum + exchange.tool_calls.length, 0),
  }
}

export function downloadText(content, filename, mimeType, withBom = false) {
  const blob = new Blob([withBom ? '\ufeff' : '', content], { type: `${mimeType};charset=utf-8` })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

export function exportFilename(suffix) {
  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
  return `paper-rag-conversations-${stamp}.${suffix}`
}
