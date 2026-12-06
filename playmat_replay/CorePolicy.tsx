import './CorePolicy.css';

const QUICK_POLICY = 'playmat-rust-quick';

const QUICK_BEHAVIOR = [
  ['Mulligan London', 'Conserva con 2–5 tierras en la mano inicial y con 1–5 tras el primer mulligan. Después conserva cualquier mano. Para mandar cartas al fondo, baja una tierra si tiene más de tres. En los demás casos, prioriza el hechizo más caro.'],
  ['Tierras y juego propio', 'Juega la primera tierra disponible en la fase principal. Luego considera daño letal, hechizos, habilidades y otras jugadas según el estado de la mesa.'],
  ['Respuestas y pases', 'Con un hechizo rival en la pila, considera contrarrestar si cuesta al menos dos o si lo reconoce como remoción o limpieza. En el paso final rival puede usar el maná para robar, lanzar criaturas con destello o jugar remoción. Si no elige una acción, pasa.'],
  ['Combate y objetivos', 'Busca ataques seguros o letales y bloqueos que sobrevivan, intercambien favorablemente o eviten daño letal. Para daño directo, prioriza letal al rival. Si no lo hay, evalúa criaturas que pueda matar y después considera el daño al rival.'],
  ['Maná, modos y nombres', 'Paga colores con fuentes menos flexibles cuando puede. En los modos elige el primero. Cuando una elección de nombre llega sin candidatos, el adaptador puede ofrecer el primer nombre legal por orden alfabético.'],
  ['Respuestas repetidas', 'El adaptador puede cambiar una respuesta que el motor rechazó y volvió a pedir. El replay indica cuándo intervino esta protección.'],
] as const;

export function CorePolicy({ policy }: { policy?: string | null }) {
  return <details className="ruleset-core" id="shared-policy">
    <summary>
      <strong>Política base compartida</strong>
      {policy && <code>{policy}</code>}
    </summary>
    {policy === QUICK_POLICY ? <div className="ruleset-core-body">
      <p><strong>Playmat Quick v2.</strong> Responde cuando las reglas del agente no eligen una jugada. Las exclusiones del agente pueden limitar sus opciones y el motor de Magic valida la jugada.</p>
      <dl>{QUICK_BEHAVIOR.map(([label, detail]) => <div key={label}>
        <dt>{label}</dt><dd>{detail}</dd>
      </div>)}</dl>
    </div> : <p className="ruleset-core-body">{policy
      ? 'Este visor todavía no tiene un resumen de esa política.'
      : 'Este archivo no identifica la política base.'}</p>}
  </details>;
}
