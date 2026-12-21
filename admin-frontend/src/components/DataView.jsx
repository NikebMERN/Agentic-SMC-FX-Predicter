import { formatSettingKey, readableValue } from "../utils/formatters.js";

const isObject = (v) => v !== null && typeof v === "object";

/** An object as labelled rows instead of raw JSON. Nested objects become sub-lists. */
export default function DataView({ data }) {
  const entries = Object.entries(data || {});
  if (!entries.length) return <p className="text-xs text-[#8b949e]">Nothing recorded.</p>;
  const simple = entries.filter(([, v]) => !isObject(v) || Array.isArray(v));
  const nested = entries.filter(([, v]) => isObject(v) && !Array.isArray(v));
  return (
    <div className="space-y-2 text-xs">
      {simple.length > 0 && (
        <dl className="grid gap-x-6 gap-y-1 sm:grid-cols-2">
          {simple.map(([k, v]) => (
            <div key={k} className="flex justify-between gap-3 border-b border-[#21262d] py-0.5">
              <dt className="text-[#8b949e]">{formatSettingKey(k)}</dt>
              <dd className="break-words text-right text-[#e6edf3]">{readableValue(v)}</dd>
            </div>
          ))}
        </dl>
      )}
      {nested.map(([k, v]) => (
        <div key={k}>
          <p className="mb-1 font-medium text-[#c9d1d9]">{formatSettingKey(k)}</p>
          <div className="pl-3"><DataView data={v} /></div>
        </div>
      ))}
    </div>
  );
}
