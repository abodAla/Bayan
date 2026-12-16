export function Pager({offset, next, busy, size, change}: {
  offset: number; next: boolean; busy: boolean; size: number; change: (value: number) => void;
}) {
  return <div className="in-pager"><span>الصفحة {Math.floor(offset / size) + 1}</span><div>
    <button type="button" disabled={busy || !offset} onClick={() => change(offset - size)}>السابق</button>
    <button type="button" disabled={busy || !next} onClick={() => change(offset + size)}>التالي</button>
  </div></div>;
}
