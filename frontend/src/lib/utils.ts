import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/**
 * Random RFC 4122 version-4 UUID.
 *
 * `crypto.randomUUID()` only exists in secure contexts (HTTPS or localhost). The app is also served
 * over plain HTTP on a LAN (docs/sharing.md) and inside the Docker e2e network (http://web), where
 * calling it throws and a just-typed message was silently dropped. `crypto.getRandomValues()` is
 * available in every context, so it is used as the fallback.
 */
export function newUuid(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40; // version 4
  b[8] = (b[8] & 0x3f) | 0x80; // RFC 4122 variant
  const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}
