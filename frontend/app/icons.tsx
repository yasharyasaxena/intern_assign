import type { ReactNode } from "react";

const paths = {
  brand: <><path d="M4 19 20 5M10 5h10v10M4 12V5h6M12 19H4v-7"/></>,
  inbox: <><path d="M3 13l3-7h12l3 7v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/><path d="M3 13h5l2 3h4l2-3h5"/></>,
  invoice: <><path d="M7 3h7l4 4v14H6V4a1 1 0 0 1 1-1z"/><path d="M14 3v5h4M9 12h6m-6 4h6"/></>,
  activity: <path d="M3 12h4l3-7 4 14 3-7h4"/>,
  card: <><rect x="3" y="5" width="18" height="14" rx="3"/><path d="M3 10h18m-14 5h3"/></>,
  flag: <path d="M5 21V4m0 1c5-5 9 4 14 0v10c-5 4-9-5-14 0"/>,
  clock: <><circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/></>,
  mail: <><rect x="3" y="5" width="18" height="14" rx="3"/><path d="m4 7 8 6 8-6"/></>,
  search: <><circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 4 4"/></>,
  arrow: <path d="m9 6 6 6-6 6"/>,
  close: <path d="m6 6 12 12M18 6 6 18"/>,
  panel: <><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16m4-11h2m-2 4h2"/></>,
  check: <path d="m5 12 4 4L19 6"/>,
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof paths;

export default function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">{paths[name]}</svg>;
}
