import { useEffect, type DependencyList, type EffectCallback } from 'react';
import { deferEffect } from '@/utils/deferEffect';

/** For request effects only. Listeners and immediate UI resets belong in useEffect. */
export function useRequestEffect(start: EffectCallback, dependencies: DependencyList) {
  useEffect(() => deferEffect(start), dependencies);
}
