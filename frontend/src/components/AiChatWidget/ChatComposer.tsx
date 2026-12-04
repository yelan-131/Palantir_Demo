import { useRef, useState } from 'react';
import { Button, Input, Tooltip } from 'antd';
import { CloseOutlined, PaperClipOutlined, PlusOutlined, SendOutlined, StopOutlined } from '@/components/Icon/ant';

interface ChatComposerProps {
  input: string;
  enabled: boolean;
  sending: boolean;
  onChange: (value: string) => void;
  onSend: (value: string, attachments: File[]) => Promise<boolean>;
  onStop: () => void;
}

export function ChatComposer({ input, enabled, sending, onChange, onSend, onStop }: ChatComposerProps) {
  const [files, setFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);

  const addFiles = (incoming: FileList | null) => {
    if (!incoming?.length || !enabled || sending) return;
    const selected = Array.from(incoming);
    setFiles(previous => [...previous, ...selected]);
  };

  const submit = async () => {
    if (!enabled || sending || (!input.trim() && !files.length)) return;
    if (await onSend(input, files)) setFiles([]);
  };

  return (
    <div
      className={`ai-chat-input ai-chat-composer${dragging ? ' is-dragging-files' : ''}`}
      onDragOver={event => {
        if (!event.dataTransfer.types.includes('Files')) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = enabled && !sending ? 'copy' : 'none';
        setDragging(enabled && !sending);
      }}
      onDragLeave={event => {
        if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false);
      }}
      onDrop={event => {
        setDragging(false);
        if (!event.dataTransfer.types.includes('Files')) return;
        event.preventDefault();
        addFiles(event.dataTransfer.files);
      }}
    >
      {dragging && <div className="ai-chat-drop-hint">松开鼠标添加附件</div>}
      {files.length > 0 && (
        <div className="ai-chat-attachments">
          {files.map((file, index) => (
            <span className="ai-chat-attachment" key={`${file.name}-${index}`}>
              <PaperClipOutlined />
              <span title={file.name}>{file.name}</span>
              <Button type="text" size="small" icon={<CloseOutlined />} disabled={sending}
                aria-label={`移除附件 ${file.name}`}
                onClick={() => setFiles(previous => previous.filter((_, fileIndex) => fileIndex !== index))} />
            </span>
          ))}
        </div>
      )}
      <input type="file" hidden ref={picker} multiple onChange={event => {
        addFiles(event.currentTarget.files);
        event.currentTarget.value = '';
      }} />
      <Tooltip title="添加或拖入附件">
        <Button aria-label="添加附件" icon={<PlusOutlined />} disabled={!enabled || sending} onClick={() => picker.current?.click()} />
      </Tooltip>
      <Input.TextArea
        value={input}
        placeholder="问我当前页面的问题，或让我准备待确认操作..."
        autoSize={{ minRows: 1, maxRows: 3 }}
        disabled={sending}
        onChange={event => onChange(event.target.value)}
        onPressEnter={event => {
          if (!event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            void submit();
          }
        }}
      />
      {sending ? (
        <Button danger aria-label="停止生成" icon={<StopOutlined />} onClick={onStop} />
      ) : (
        <Button type="primary" aria-label="发送消息" icon={<SendOutlined />}
          disabled={!enabled || (!input.trim() && !files.length)} onClick={() => void submit()} />
      )}
    </div>
  );
}
