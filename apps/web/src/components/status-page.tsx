/** Shared layout for the 404 and error screens: a status pill, a heading, one calm sentence, an
 * optional detail chip and a few actions. Deliberately sparse; it shows only what is true. */
export function StatusPage({
  testId,
  tone,
  pill,
  title,
  children,
  chip,
  actions,
  extra,
}: {
  testId: string;
  tone: "neutral" | "danger";
  pill?: string;
  title: string;
  children: React.ReactNode;
  chip?: React.ReactNode;
  actions: React.ReactNode;
  extra?: React.ReactNode;
}) {
  return (
    <div
      data-testid={testId}
      className="mx-auto flex min-h-[70vh] w-full max-w-xl flex-col items-center justify-center px-4 py-12 text-center"
    >
      {pill && (
        <div className="mb-6 inline-flex items-center gap-2 rounded-full bg-surface-low px-3 py-1 font-mono text-[11px] font-medium uppercase tracking-wider text-muted">
          <span
            aria-hidden
            className={`h-1.5 w-1.5 rounded-full ${tone === "danger" ? "bg-danger" : "bg-primary"}`}
          />
          {pill}
        </div>
      )}
      <h1 className="text-[28px] font-semibold leading-9 tracking-[-0.03em] md:text-4xl md:leading-[44px]">
        {title}
      </h1>
      <p className="mt-3 max-w-md text-base leading-relaxed text-muted">
        {children}
      </p>
      {chip && (
        <div className="mt-5 max-w-full truncate rounded-lg bg-surface-low px-3 py-1.5 font-mono text-xs text-muted">
          {chip}
        </div>
      )}
      <div className="mt-8 flex w-full flex-col items-stretch justify-center gap-2 sm:w-auto sm:flex-row">
        {actions}
      </div>
      {extra && <div className="mt-8 w-full text-left">{extra}</div>}
    </div>
  );
}
