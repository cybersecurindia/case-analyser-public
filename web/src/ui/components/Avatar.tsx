import type { HTMLAttributes } from 'react';
import { cx } from '../lib/cx';
import { avatarSlot, initials } from '../lib/avatar';
import type { Tone } from '../lib/tones';
import { toneFill } from '../lib/tones';
import './Avatar.css';

export type AvatarSize = 'xs' | 'sm' | 'md' | 'lg' | 'xl' | number;
const SIZES: Record<Exclude<AvatarSize, number>, number> = { xs: 22, sm: 28, md: 36, lg: 44, xl: 64 };

export interface AvatarProps extends Omit<HTMLAttributes<HTMLSpanElement>, 'children'> {
  /** Person / entity name — drives initials and the deterministic soft colour. */
  name: string;
  /** Optional photo URL. */
  src?: string;
  size?: AvatarSize;
  /** Outline ring in the surface colour (used when stacked). */
  ring?: boolean;
  /** Small presence/status dot. */
  status?: Tone;
  /** Override the colour seed (e.g. an id) while keeping the visible name. */
  seed?: string;
}

export function Avatar({ name, src, size = 'md', ring, status, seed, className, style, ...rest }: AvatarProps) {
  const px = typeof size === 'number' ? size : SIZES[size];
  const slot = avatarSlot(seed ?? name);
  return (
    <span
      role="img"
      aria-label={name}
      title={name}
      className={cx('ui-avatar', `ui-avatar--c${slot}`, ring && 'ui-avatar--ring', className)}
      style={{ ...style, width: px, height: px, fontSize: Math.max(9, Math.round(px * 0.38)) }}
      {...rest}
    >
      {src ? <img src={src} alt="" draggable={false} /> : <span aria-hidden="true">{initials(name)}</span>}
      {status && <span className="ui-avatar__status" style={{ background: toneFill(status) }} aria-hidden="true" />}
    </span>
  );
}

export interface AvatarStackProps extends Omit<HTMLAttributes<HTMLDivElement>, 'children'> {
  people: Array<{ name: string; src?: string; seed?: string }>;
  /** Avatars shown before the "+N" counter. */
  max?: number;
  size?: AvatarSize;
  /** Accessible label prefix (default "People"). */
  label?: string;
}

export function AvatarStack({ people, max = 4, size = 'sm', label = 'People', className, ...rest }: AvatarStackProps) {
  const shown = people.slice(0, max);
  const extra = people.length - shown.length;
  const px = typeof size === 'number' ? size : SIZES[size];
  return (
    <div
      role="group"
      aria-label={`${label}: ${people.map((p) => p.name).join(', ')}`}
      className={cx('ui-avstack', className)}
      style={{ ['--_ov' as string]: `${Math.round(px * -0.24)}px` }}
      {...rest}
    >
      {shown.map((p, i) => (
        <Avatar key={`${p.name}-${i}`} name={p.name} src={p.src} seed={p.seed} size={size} ring aria-hidden="true" />
      ))}
      {extra > 0 && (
        <span className="ui-avatar ui-avatar--more ui-avatar--ring" style={{ width: px, height: px, fontSize: Math.max(9, Math.round(px * 0.34)) }} aria-hidden="true">
          +{extra}
        </span>
      )}
    </div>
  );
}
