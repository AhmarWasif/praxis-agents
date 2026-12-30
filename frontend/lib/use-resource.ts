"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { get } from "./api";

export interface Resource<T> {
  data: T | null;
  error: unknown;
  reload: () => Promise<void>;
}

/** Reads one resource, and again every ``every(data)`` milliseconds. Return 0
 * to stop. Nothing is asked while the page is hidden.
 */
export function useResource<T>(
  path: string | null,
  every: (data: T) => number = () => 0,
): Resource<T> {
  const [state, setState] = useState<{
    path: string | null;
    data: T | null;
    error: unknown;
  }>({ path: null, data: null, error: null });
  const latest = useRef(0);
  const wait = useRef(every);
  useEffect(() => {
    wait.current = every;
  });

  const reload = useCallback(async () => {
    if (!path) return;
    const mine = ++latest.current;
    try {
      const data = await get<T>(path);
      if (mine === latest.current) setState({ path, data, error: null });
    } catch (error) {
      if (mine === latest.current)
        setState((old) => ({
          path,
          data: old.path === path ? old.data : null,
          error,
        }));
    }
  }, [path]);

  useEffect(() => {
    void reload();
    return () => {
      latest.current++;
    };
  }, [reload]);

  const current = state.path === path;
  const data = current ? state.data : null;
  const error = current ? state.error : null;
  const delay = error ? 5_000 : data ? wait.current(data) : 0;
  useEffect(() => {
    if (!delay) return;
    const timer = setTimeout(function again() {
      if (document.hidden) document.addEventListener("visibilitychange", again, { once: true });
      else void reload();
    }, delay);
    return () => clearTimeout(timer);
  }, [delay, state, reload]);

  return { data, error, reload };
}
