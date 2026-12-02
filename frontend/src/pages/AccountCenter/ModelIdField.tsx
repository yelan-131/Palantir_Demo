import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react';
import type { AriaAttributes, ComponentRef, KeyboardEvent } from 'react';
import { AutoComplete, Button, Spin } from 'antd';
import { ChevronDown, Search } from 'lucide-react';
import { Icon } from '@/components/Icon';
import type { DiscoveredAIModel } from '@/services/api';
import './modelIdField.css';

interface ModelIdFieldProps extends AriaAttributes {
  value?: string;
  onChange?: (id: string) => void;
  onSelectModel?: (model: DiscoveredAIModel) => void;
  models: readonly DiscoveredAIModel[];
  takenIds: ReadonlySet<string>;
  onQuery: () => void;
  loading: boolean;
  queried?: boolean;
  error?: string;
  disabled?: boolean;
  id?: string;
}

type AutoCompleteRef = ComponentRef<typeof AutoComplete>;

const ModelIdField = forwardRef<AutoCompleteRef, ModelIdFieldProps>(function ModelIdField({
  value,
  onChange,
  onSelectModel,
  models,
  takenIds,
  onQuery,
  loading,
  queried,
  error,
  disabled,
  ...fieldProps
}, ref) {
  const [open, setOpen] = useState(false);
  const [keyword, setKeyword] = useState('');
  const control = useRef<AutoCompleteRef>(null);
  const queryButton = useRef<HTMLButtonElement>(null);
  useImperativeHandle(ref, () => control.current!, []);

  useEffect(() => {
    if (!disabled) return;
    setOpen(false);
    setKeyword('');
  }, [disabled]);

  const filter = keyword.trim().toLowerCase();
  const options = models.filter(model => (
    model.id.toLowerCase().includes(filter) || model.name?.toLowerCase().includes(filter)
  )).map(model => {
    const taken = takenIds.has(model.id);
    const name = model.name || model.id;
    return {
      value: model.id,
      model,
      disabled: taken,
      label: (
        <span className="model-id-option" title={name === model.id ? model.id : `${name} · ${model.id}`}>
          <span className="model-id-option-name">
            <strong>{name}</strong>
            {name !== model.id && <small>{model.id}</small>}
          </span>
          {taken && <small className="model-id-option-taken">已添加</small>}
        </span>
      ),
    };
  });

  const updateOpen = (next: boolean) => {
    if (!next && queryButton.current?.contains(document.activeElement)) return;
    setOpen(next);
    if (!next) setKeyword('');
  };

  const handleInputKey = (event: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      if (open) {
        event.stopPropagation();
        updateOpen(false);
      }
      return;
    }
    if (!open || event.key !== 'Tab') return;
    event.stopPropagation();
    if (!event.shiftKey && queryButton.current) {
      event.preventDefault();
      queryButton.current.focus();
    } else {
      updateOpen(false);
    }
  };

  const handleQueryKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    if (event.key === 'Escape' || event.key === 'Tab') {
      if (event.key === 'Escape' || event.shiftKey) event.preventDefault();
      control.current?.focus();
      if (event.key === 'Escape' || !event.shiftKey) updateOpen(false);
    }
  };

  const emptyMessage = models.length ? '没有匹配的模型'
    : queried ? '该服务未返回可用模型'
    : '可直接输入模型 ID，或查询当前服务';

  return (
    <AutoComplete
      {...fieldProps}
      ref={control}
      className="model-id-field"
      classNames={{ popup: { root: 'model-id-popup' } }}
      popupMatchSelectWidth={300}
      placeholder="输入或选择模型 ID"
      suffixIcon={<Icon icon={ChevronDown} size={14} />}
      value={value}
      disabled={disabled}
      open={open && !disabled}
      onFocus={() => updateOpen(true)}
      onOpenChange={updateOpen}
      onInputKeyDown={handleInputKey}
      onChange={onChange}
      onSearch={setKeyword}
      onSelect={(_id, option) => onSelectModel?.(option.model)}
      options={options}
      filterOption={false}
      defaultActiveFirstOption={false}
      notFoundContent={!loading && !error ? <span role="status">{emptyMessage}</span> : <span aria-hidden="true" />}
      popupRender={menu => (
        <div>
          <div className="model-id-popup-actions">
            <Button
              ref={queryButton}
              size="small"
              type="text"
              icon={loading ? <Spin size="small" /> : <Icon icon={Search} size={14} />}
              aria-disabled={loading}
              onMouseDown={event => event.preventDefault()}
              onKeyDown={handleQueryKey}
              onBlur={event => {
                const input = control.current?.nativeElement;
                if (!input?.contains(event.relatedTarget)) updateOpen(false);
              }}
              onClick={() => {
                if (loading) return;
                control.current?.focus();
                onQuery();
              }}
            >
              {error && !loading ? '重试查询' : '查询可用模型'}
            </Button>
          </div>
          {loading && <p className="model-id-popup-status" role="status">正在读取模型列表</p>}
          {error && <p className="model-id-popup-status is-error" role="alert">{error}</p>}
          {(options.length > 0 || (!loading && !error)) && menu}
        </div>
      )}
    />
  );
});

export default ModelIdField;
