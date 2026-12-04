// The DSH SDK transport forwards durable events. Relay native text chunks on
// the same connection without publishing reasoning, tool arguments or prompts.
export const name = 'platform-text-stream';

export function apply(ctx) {
  ctx.on('agent/assistant-stream', ({ agent, frame }) => {
    if (frame.type !== 'chunk' || frame.chunk.type !== 'text-delta' || !frame.chunk.text) return;
    const notification = {
      jsonrpc: '2.0',
      method: 'session.assistant.text',
      params: {
        sessionId: String(agent.session.id),
        attemptId: String(frame.attemptId),
        block: frame.chunk.index,
        text: frame.chunk.text,
      },
    };
    process.stdout.write(`${JSON.stringify(notification)}\n`);
  }, { global: true });
}
