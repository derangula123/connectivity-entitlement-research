import { useEffect, useState, useCallback, useRef } from 'react';

interface UsePollingResult<T> {
  data: T | null;
  loading: boolean;
  error: Error | null;
  lastUpdated: Date | null;
  refetch: () => Promise<void>;
}

export function usePolling<T>(
  fetcher: () => Promise<T>,
  intervalMs: number = 3000,
  enabled: boolean = true
): UsePollingResult<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<Error | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  // Track in-flight requests so that:
  //  1. A new poll interval tick is skipped while a previous request is still
  //     in-flight (prevents piling up concurrent requests to the backend).
  //  2. A monotonically-increasing sequence counter ensures that a slow stale
  //     response can never overwrite a faster, newer response.
  const inFlightRef = useRef(false);
  const sequenceRef = useRef(0);

  const execute = useCallback(async () => {
    // Skip if a request is already in-flight (interval tick overlap).
    if (inFlightRef.current) return;

    inFlightRef.current = true;
    const mySeq = ++sequenceRef.current;

    try {
      const result = await fetcherRef.current();
      // Discard if a newer request has already finished.
      if (mySeq < sequenceRef.current) return;
      setData(result);
      setError(null);
      setLastUpdated(new Date());
    } catch (err) {
      if (mySeq < sequenceRef.current) return;
      // On error: preserve previously-fetched data; only update the error
      // indicator so the UI can show a subtle warning without wiping telemetry.
      setError(err instanceof Error ? err : new Error(String(err)));
    } finally {
      inFlightRef.current = false;
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!enabled) {
      // Reset in-flight guard when polling is disabled so it starts clean
      // when re-enabled (e.g. after authentication).
      inFlightRef.current = false;
      return;
    }

    // Initial fetch
    void execute();

    const interval = setInterval(() => void execute(), intervalMs);
    return () => clearInterval(interval);
  }, [execute, intervalMs, enabled]);

  return { data, loading, error, lastUpdated, refetch: execute };
}
