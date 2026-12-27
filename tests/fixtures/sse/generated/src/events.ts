export type DoneEvent = {
  count: number;
  type: "done";
};

export type FixtureEvent = NestedEvent | DoneEvent;

export type Metadata = {
  labels: string[];
  limits: { [key: string]: number };
  mode?: "fast" | "full";
  note?: string | null;
};

export type NestedEvent = {
  children?: NestedEvent[];
  externalId: string;
  metadata: Metadata;
  type: "nested";
};
