export type EventNotification = {
  notification_id: string;
  event_id: string;
  event_type: string;
  thread_id: string;
  title: string;
  status: string;
  payload: Record<string, unknown>;
  created_at: string;
};

export function mergeEventNotifications(
  current: EventNotification[],
  fresh: EventNotification[],
): EventNotification[] {
  const merged = new Map(current.map((item) => [item.notification_id, item]));
  for (const item of fresh) {
    if (!merged.has(item.notification_id)) merged.set(item.notification_id, item);
  }
  return [...merged.values()].sort((left, right) =>
    right.created_at.localeCompare(left.created_at),
  );
}
