export function assignmentDeliveryMessage(state: string | null | undefined) {
  switch (state) {
    case "skipped":
      return "应用消息未发送，责任人可登录系统查看任务。";
    case "pending":
      return "应用消息排队发送中，责任人可在系统查看任务。";
    case "sending":
      return "应用消息正在发送，责任人可在系统查看任务。";
    case "sent":
      return "应用消息已发送，责任人可在企业微信或系统中查看任务。";
    case "failed":
    case "blocked":
      return "应用消息发送失败，责任人仍可登录系统查看任务。";
    default:
      return "应用消息送达状态待核实，责任人可登录系统查看任务。";
  }
}

export function normalizeMailbox(raw: string): string | null {
  if (/[\u0000-\u001f\u007f]/.test(raw)) return null;
  let value = raw.normalize("NFKC").trim();
  const named = value.match(/^[^<>]*<([^<>]+)>$/u);
  if (named) value = named[1].trim();
  value = value.replace(/^mailto:/i, "");
  if (
    value.length > 254 ||
    !/^[^\s@<>,;:"\\]+@[^\s@<>,;:"\\]+\.[^\s@<>,;:"\\]+$/u.test(value)
  )
    return null;
  const [local, domain] = value.split("@");
  if (
    domain
      .split(".")
      .some((part) => !part || part.startsWith("-") || part.endsWith("-"))
  )
    return null;
  return `${local}@${domain.toLowerCase()}`;
}

export function attendeeRecipientIds(draft: {
  host_id?: string;
  attendee_ids?: string[];
}): string[] {
  return [...new Set([draft.host_id, ...(draft.attendee_ids || [])])].filter(
    (id): id is string => Boolean(id),
  );
}

export function syncAttendeeRecipients(
  draft: {
    host_id?: string;
    attendee_ids?: string[];
    recipient_ids?: string[];
    recipient_customized?: boolean;
    cc_ids?: string[];
  },
  previousAttendees: string[],
  reset = false,
) {
  const attendees = attendeeRecipientIds(draft);
  const inherited = new Set([...previousAttendees, ...attendees]);
  const extras = reset
    ? []
    : (draft.recipient_ids || []).filter((id) => !inherited.has(id));
  const chosen = new Set(draft.recipient_ids || []);
  const previous = new Set(previousAttendees);
  const defaults =
    reset || !draft.recipient_customized
      ? attendees
      : attendees.filter((id) => chosen.has(id) || !previous.has(id));
  const recipients = [...new Set([...defaults, ...extras])];
  return {
    attendees,
    recipients,
    cc: [...new Set(draft.cc_ids || [])].filter(
      (id) => !recipients.includes(id),
    ),
  };
}
