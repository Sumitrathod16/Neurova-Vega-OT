import { useEffect, useRef, useState } from 'react';

export function useCaseSocket(apiBaseUrl, caseId, enabled, onMessage) {
  const [connectionStatus, setConnectionStatus] = useState('offline');
  const onMessageRef = useRef(onMessage);

  useEffect(() => {
    onMessageRef.current = onMessage;
  }, [onMessage]);

  useEffect(() => {
    if (!enabled) {
      setConnectionStatus('offline');
      return undefined;
    }

    let disposed = false;
    let socket;
    let reconnectTimer;
    let reconnectDelay = 500;

    const connect = () => {
      if (disposed || !navigator.onLine) {
        setConnectionStatus('offline');
        return;
      }

      setConnectionStatus('connecting');
      const wsBaseUrl = apiBaseUrl.replace(/^http/, 'ws');
      socket = new WebSocket(`${wsBaseUrl}/ws/${encodeURIComponent(caseId)}`);
      socket.onopen = () => {
        reconnectDelay = 500;
        setConnectionStatus('connected');
      };
      socket.onmessage = (message) => {
        try {
          onMessageRef.current(JSON.parse(message.data));
        } catch {
          setConnectionStatus('error');
        }
      };
      socket.onerror = () => socket.close();
      socket.onclose = () => {
        if (disposed) return;
        setConnectionStatus('offline');
        reconnectTimer = window.setTimeout(connect, reconnectDelay);
        reconnectDelay = Math.min(reconnectDelay * 2, 10000);
      };
    };

    const reconnectWhenOnline = () => {
      if (socket?.readyState !== WebSocket.OPEN && socket?.readyState !== WebSocket.CONNECTING) connect();
    };
    const markOffline = () => setConnectionStatus('offline');

    connect();
    window.addEventListener('online', reconnectWhenOnline);
    window.addEventListener('offline', markOffline);

    return () => {
      disposed = true;
      window.clearTimeout(reconnectTimer);
      window.removeEventListener('online', reconnectWhenOnline);
      window.removeEventListener('offline', markOffline);
      socket?.close();
    };
  }, [apiBaseUrl, caseId, enabled]);

  return connectionStatus;
}
