import type { LayoutControl } from './designerTypes';

export function initialLayoutHistory(controls: LayoutControl[]) {
  return { controls, saved: controls, history: [] as LayoutControl[][], future: [] as LayoutControl[][] };
}

type LayoutHistory = ReturnType<typeof initialLayoutHistory>;

export function updateLayoutHistory(state: LayoutHistory, controls: LayoutControl[]): LayoutHistory {
  if (controls === state.controls) return state;
  return { ...state, controls, history: [...state.history.slice(-19), state.controls], future: [] };
}

export function stepLayoutHistory(state: LayoutHistory, direction: 'undo' | 'redo'): LayoutHistory {
  const from = direction === 'undo' ? 'history' : 'future';
  const to = direction === 'undo' ? 'future' : 'history';
  const controls = state[from][state[from].length - 1];
  if (!controls) return state;
  return { ...state, controls, [from]: state[from].slice(0, -1), [to]: [...state[to].slice(-19), state.controls] };
}

export function layoutChanged({ controls, saved }: LayoutHistory) {
  return controls !== saved && JSON.stringify(controls) !== JSON.stringify(saved);
}
