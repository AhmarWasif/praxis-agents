/** What the scripted backend says about itself. The real API never does. */
export interface Demo {
  scripted: boolean;
  project?: { name: string; objective: string };
  document?: { name: string; text: string };
  answers?: { question: string; answer: string }[];
  examples?: { title: string; text: string; about: string; input: Record<string, string> }[];
}
