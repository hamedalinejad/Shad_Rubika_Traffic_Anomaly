import { useMemo } from "react";

export type SimplePoint = {
  label: string;
  value: number;
  full?: string;
};

type Props = {
  data: SimplePoint[];
  height?: number;
  valueFormatter?: (v: number) => string;
  stroke?: string;
  fill?: string;
};

/**
 * Zero-dependency SVG line chart.
 * Avoids Recharts ResponsiveContainer sizing issues on nested layouts.
 */
export default function SimpleLineChart({
  data,
  height = 320,
  valueFormatter = (v) => String(v),
  stroke = "#2563eb",
  fill: _fill = "rgba(37,99,235,0.14)",
}: Props) {
  const model = useMemo(() => {
    const pts = (data || []).filter((d) => Number.isFinite(Number(d.value)));
    if (!pts.length) return null;

    const values = pts.map((d) => Number(d.value));
    let min = Math.min(...values);
    let max = Math.max(...values);
    if (min === max) {
      const pad = Math.max(Math.abs(min) * 0.05, 1);
      min -= pad;
      max += pad;
    } else {
      const pad = (max - min) * 0.08;
      min = Math.max(0, min - pad);
      max = max + pad;
    }

    const padL = 56;
    const padR = 16;
    const padT = 16;
    const padB = 28;
    const width = 900;
    const innerW = width - padL - padR;
    const innerH = height - padT - padB;

    const coords = pts.map((d, i) => {
      const x = padL + (pts.length === 1 ? innerW / 2 : (i / (pts.length - 1)) * innerW);
      const y = padT + (1 - (Number(d.value) - min) / (max - min)) * innerH;
      return { x, y, ...d, value: Number(d.value) };
    });

    const line = coords.map((c, i) => `${i === 0 ? "M" : "L"} ${c.x.toFixed(2)} ${c.y.toFixed(2)}`).join(" ");
    const area =
      line +
      ` L ${coords[coords.length - 1].x.toFixed(2)} ${(padT + innerH).toFixed(2)}` +
      ` L ${coords[0].x.toFixed(2)} ${(padT + innerH).toFixed(2)} Z`;

    const yTicks = 4;
    const ticks = Array.from({ length: yTicks + 1 }, (_, i) => {
      const t = i / yTicks;
      const v = max - t * (max - min);
      const y = padT + t * innerH;
      return { v, y };
    });

    // sparse x labels
    const xLabelIdx = new Set<number>();
    const maxLabels = 6;
    if (pts.length <= maxLabels) {
      pts.forEach((_, i) => xLabelIdx.add(i));
    } else {
      for (let i = 0; i < maxLabels; i++) {
        xLabelIdx.add(Math.round((i * (pts.length - 1)) / (maxLabels - 1)));
      }
    }

    return { width, height, padL, padT, padB, innerH, coords, line, area, ticks, xLabelIdx, min, max };
  }, [data, height]);

  if (!model) {
    return (
      <div style={{ height, display: "grid", placeItems: "center", color: "#94a3b8", fontSize: 13 }}>
        No samples to plot
      </div>
    );
  }

  const { width, coords, line, area, ticks, xLabelIdx, padL } = model;

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      width="100%"
      height={height}
      role="img"
      aria-label="Traffic line chart"
      style={{ display: "block" }}
    >
      <defs>
        <linearGradient id="simpleFill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={stroke} stopOpacity="0.28" />
          <stop offset="100%" stopColor={stroke} stopOpacity="0.02" />
        </linearGradient>
      </defs>

      {ticks.map((t, i) => (
        <g key={i}>
          <line
            x1={padL}
            x2={width - 16}
            y1={t.y}
            y2={t.y}
            stroke="#e2e8f0"
            strokeDasharray="3 3"
          />
          <text x={padL - 8} y={t.y + 3} textAnchor="end" fontSize="10" fill="#64748b">
            {valueFormatter(t.v)}
          </text>
        </g>
      ))}

      <path d={area} fill="url(#simpleFill)" stroke="none" />
      <path d={line} fill="none" stroke={stroke} strokeWidth="2.4" strokeLinejoin="round" strokeLinecap="round" />

      {coords.map((c, i) =>
        xLabelIdx.has(i) ? (
          <text key={`x-${i}`} x={c.x} y={height - 8} textAnchor="middle" fontSize="10" fill="#64748b">
            {c.label}
          </text>
        ) : null,
      )}

      {/* last point marker */}
      {coords.length > 0 && (
        <circle
          cx={coords[coords.length - 1].x}
          cy={coords[coords.length - 1].y}
          r="4"
          fill={stroke}
          stroke="#fff"
          strokeWidth="1.5"
        />
      )}
    </svg>
  );
}
