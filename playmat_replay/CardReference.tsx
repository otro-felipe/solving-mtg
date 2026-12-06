import { Fragment, useId, useState, useSyncExternalStore, type ReactNode } from 'react';
import { pictureCard } from '@playmat/app/ui/tokenArt';
import { toImageLink, type CardImageRef } from '@playmat/core/images/imageLinks';
import { imageResolver, useCardImage } from '@playmat/core/images/useCardImage';
import { rulesetTextParts } from './ruleset.mjs';
import './CardReference.css';

const SCRYFALL_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
// The published Burn–UW matchup names the Fish from Beza, which differs from other tokens named Fish.
const REFERENCE_TOKEN_PRINTINGS: Record<string, string> = { Fish: 'BLB/Fish' };

function subscribeToImages(listener: () => void) {
  return imageResolver().subscribeKey(null, listener);
}

function CardArtwork({ src, card }: { src: string | null | undefined; card: string }) {
  const [failed, setFailed] = useState(false);
  if (src === null) return <span className="rules-card-preview-status" role="status">Cargando imagen…</span>;
  if (!src || failed) return <span className="rules-card-preview-status">Imagen no disponible</span>;
  return <img className="rules-card-preview-art" src={src} alt={card} referrerPolicy="no-referrer" onError={() => setFailed(true)} />;
}

function ResolvedArtwork({ reference, card }: { reference: CardImageRef; card: string }) {
  const src = useCardImage(reference);
  return <CardArtwork key={src} src={src} card={card} />;
}

function TokenArtwork({ card }: { card: string }) {
  const name = card.slice(0, -' Token'.length);
  const picture = useSyncExternalStore(subscribeToImages, () => {
    const choices = imageResolver().tokenPictures(name);
    return choices === null ? null : choices.find((choice) => choice === REFERENCE_TOKEN_PRINTINGS[name]) ?? choices[0];
  });
  const reference = picture ? pictureCard(picture) : null;
  return reference ? <ResolvedArtwork reference={reference} card={card} /> : <CardArtwork src={picture === null ? null : undefined} card={card} />;
}

function PreviewArtwork({ card }: { card: string }) {
  if (SCRYFALL_ID.test(card)) {
    return <CardArtwork src={toImageLink(`https://api.scryfall.com/cards/${card}`, 'normal')} card={card} />;
  }
  if (card.endsWith(' Token')) return <TokenArtwork card={card} />;
  return <ResolvedArtwork reference={{ name: card }} card={card} />;
}

export function CardReference({ card, children }: { card: string; children?: ReactNode }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="rules-card-link" aria-label={`Ver carta ${card}`} aria-haspopup="dialog" popoverTarget={id}
      onClick={(event) => event.stopPropagation()}>{children ?? card}</button>
    <span className="rules-card-preview" id={id} popover="auto" role="dialog" aria-labelledby={`${id}-title`}
      onToggle={(event) => setOpen(event.nativeEvent.newState === 'open')}>
      <span className="rules-card-preview-header">
        <strong id={`${id}-title`}>{children ?? card}</strong>
        <button type="button" aria-label="Cerrar vista de carta" popoverTarget={id} popoverTargetAction="hide">×</button>
      </span>
      {open && <PreviewArtwork key={card} card={card} />}
    </span>
  </>;
}

export function RulesetText({ text, cards }: { text: string; cards?: readonly string[] }) {
  return <>{rulesetTextParts(text, cards).map((part, index) => part.card
    ? <CardReference key={index} card={part.card}>{part.text}</CardReference>
    : <Fragment key={index}>{part.text}</Fragment>)}</>;
}
