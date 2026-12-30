/** One set of line icons, drawn on a 24-unit grid. Always decoration: the text
 * beside them says what they mean.
 */
const PATHS = {
  projects: "M12 3 3 7.5l9 4.5 9-4.5L12 3ZM3 12l9 4.5 9-4.5M3 16.5 12 21l9-4.5",
  discovery: "M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h5M14 3l5 5v3M14 3v5h5M9 12h3M9 8h2M16.5 19a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM18.5 18.5 21 21",
  studio: "M9 5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM20 5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM14.5 19a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM9 5h6M7.5 7.2l3.3 9.5M16.5 7.2l-3.3 9.5",
  runs: "M12 3l7.5 2.8v5.4c0 4.6-3.1 8-7.5 9.8-4.4-1.8-7.5-5.2-7.5-9.8V5.8L12 3ZM8.8 12l2.2 2.2 4.2-4.4",
  chevron: "m9 6 6 6-6 6",
  collapse: "M4 5h16v14H4zM9.5 5v14M16 9.5 13.5 12l2.5 2.5",
  plus: "M12 5v14M5 12h14",
  minus: "M5 12h14",
  fit: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
  upload: "M12 16V4M7 9l5-5 5 5M4 16v4h16v-4",
  document: "M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8l-5-5ZM14 3v5h5M9 13h6M9 17h4",
  check: "m5 12.5 4.5 4.5L19 7.5",
  alert: "M12 4 2.8 20h18.4L12 4ZM12 10v4.5M12 17.2v.3",
  question: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM9.7 9.4a2.4 2.4 0 1 1 3.4 2.3c-.8.4-1.1.9-1.1 1.8M12 16.6v.3",
  person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM5 20c.6-3.4 3.3-5 7-5s6.4 1.6 7 5",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3.5 2",
  play: "M8 5v14l11-7L8 5Z",
  arrow: "M5 12h14M13 6l6 6-6 6",
  tool: "m8.5 8-4 4 4 4M15.5 8l4 4-4 4",
  model: "M12 3v4M12 17v4M3 12h4M17 12h4M12 8.5l1 2.5 2.5 1-2.5 1-1 2.5-1-2.5L8.5 12l2.5-1 1-2.5Z",
  handoff: "M4 8h13M13 4l4 4-4 4M20 16H7M11 12l-4 4 4 4",
  input: "M10 4h9v16h-9M4 12h10M10.5 8.5 14 12l-3.5 3.5",
  output: "M14 4H5v16h9M10 12h10M16.5 8.5 20 12l-3.5 3.5",
  note: "M12 8v5M12 16v.3M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z",
  close: "M6 6l12 12M18 6 6 18",
  edit: "m14.5 5.5 4 4L8 20H4v-4L14.5 5.5Z",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d={PATHS[name]} />
    </svg>
  );
}
