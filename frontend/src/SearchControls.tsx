import { useEffect, useId, useLayoutEffect, useRef, useState, type InputHTMLAttributes } from "react";
import { createPortal } from "react-dom";
import { Check, ChevronDown, Search, X } from "lucide-react";

function SearchField({ value, onChange, ...input }: Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "type"> & {
  value: string; onChange: (value: string) => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  return <div className="search-field">
    <Search size={16} aria-hidden="true" />
    <input {...input} ref={ref} type="text" value={value} onChange={event => onChange(event.target.value)} />
    {value && !input.disabled && <button type="button" aria-label={`Limpiar ${input["aria-label"] || "búsqueda"}`} onMouseDown={event => event.preventDefault()} onClick={() => { onChange(""); ref.current?.focus(); }}><X size={14} aria-hidden="true" /></button>}
  </div>;
}

type SearchOption = { value: string; label: string; description?: string; keywords?: string };
const normalize = (value: string) => value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase().trim();

function SearchSelect({ label, value, options, onChange, onInputValue, placeholder = "Buscar…", disabled, required, hint }: {
  label: string; value: string; options: SearchOption[]; onChange: (value: string) => void;
  onInputValue?: (value: string) => void; placeholder?: string; disabled?: boolean; required?: boolean; hint?: string;
}) {
  const id = useId();
  const container = useRef<HTMLDivElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(-1);
  const [position, setPosition] = useState({ top: 0, left: 0, width: 0, maxHeight: 300, transform: "" });
  const selected = options.find(option => option.value === value);
  const matches = options.filter(option => normalize(`${option.label} ${option.value} ${option.description || ""} ${option.keywords || ""}`).includes(normalize(query)));
  const visible = matches.slice(0, 60);

  function close() { setOpen(false); setActive(-1); }
  function show() { setQuery(""); setActive(-1); setOpen(true); }
  function choose(option: SearchOption) { onChange(option.value); close(); }
  function moveActive(direction: number) {
    setActive(index => {
      if (!visible.length) return -1;
      if (index < 0) return direction > 0 ? 0 : visible.length - 1;
      return (index + direction + visible.length) % visible.length;
    });
  }

  useLayoutEffect(() => {
    if (!open) return;
    const bounds = container.current!.getBoundingClientRect();
    const below = window.innerHeight - bounds.bottom - 12;
    const above = bounds.top - 12;
    const placeAbove = below < Math.min(300, above);
    setPosition({ top: placeAbove ? bounds.top - 6 : bounds.bottom + 6, left: bounds.left, width: bounds.width,
      maxHeight: Math.max(60, Math.min(300, placeAbove ? above : below)), transform: placeAbove ? "translateY(-100%)" : "" });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function outside(event: PointerEvent) {
      if (!container.current?.contains(event.target as Node) && !popup.current?.contains(event.target as Node)) close();
    }
    function scroll(event: Event) { if (!popup.current?.contains(event.target as Node)) close(); }
    document.addEventListener("pointerdown", outside);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", scroll, true);
    return () => {
      document.removeEventListener("pointerdown", outside);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", scroll, true);
    };
  }, [open]);

  useEffect(() => {
    if (active >= 0) document.getElementById(`${id}-option-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [active, id]);

  return <div className="search-select field">
    <label htmlFor={id} onClick={event => event.preventDefault()}>{label}{required && <b className="required"> *</b>}</label>
    <div ref={container} className="search-select-control" data-open={open}>
      <SearchField id={id} role="combobox" aria-label={label} aria-expanded={open} aria-controls={open ? `${id}-list` : undefined}
        aria-autocomplete="list" aria-activedescendant={open && active >= 0 ? `${id}-option-${active}` : undefined}
        autoComplete="off" disabled={disabled} placeholder={placeholder} aria-required={required} aria-describedby={hint ? `${id}-hint` : undefined}
        value={open ? query : selected?.label || value}
        onFocus={() => { if (!open) show(); }}
        onClick={() => { if (!open) show(); }}
        onBlur={event => { if (!container.current?.contains(event.relatedTarget)) close(); }}
        onChange={text => { setQuery(text); setActive(-1); setOpen(true); onInputValue?.(text); }}
        onKeyDown={event => {
          if (event.key === "Escape" && open) { event.preventDefault(); close(); }
          else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (!open) show();
            else moveActive(event.key === "ArrowDown" ? 1 : -1);
          } else if (event.key === "Enter" && open) {
            event.preventDefault();
            const option = visible[active] || (visible.length === 1 ? visible[0] : undefined);
            if (option) choose(option); else close();
          } else if (event.key === "Tab") close();
        }} />
      <button className="search-select-toggle" type="button" disabled={disabled} aria-label={`Mostrar opciones de ${label}`} onMouseDown={event => event.preventDefault()} onClick={() => { if (open) close(); else { container.current?.querySelector("input")?.focus(); show(); } }}><ChevronDown size={15} aria-hidden="true" /></button>
    </div>
    {hint && <small id={`${id}-hint`}>{hint}</small>}
    {open && createPortal(<div ref={popup} className="search-select-popup" style={position}>
      {(options.length > 8 || query) && <div className="search-select-count" role="status">{matches.length} {matches.length === 1 ? "resultado" : "resultados"}{matches.length > visible.length ? " · afina la búsqueda para ver más" : ""}</div>}
      <ul id={`${id}-list`} role="listbox" aria-label={`Opciones de ${label}`}>
        {visible.map((option, index) => <li key={option.value} id={`${id}-option-${index}`} role="option" aria-selected={option.value === value}
          className={active === index ? "is-highlighted" : undefined} onMouseDown={event => event.preventDefault()} onMouseMove={() => setActive(index)} onClick={() => choose(option)}>
          <span><strong>{option.label}</strong>{option.description && <small>{option.description}</small>}</span>
          {option.value === value && <Check size={15} aria-hidden="true" />}
        </li>)}
      </ul>
      {!matches.length && <p className="search-select-empty">{onInputValue ? "Sin sugerencias. Puedes introducir la clave o el ID manualmente." : "No hay coincidencias. Prueba con otro nombre."}</p>}
    </div>, container.current?.closest("dialog") || document.body)}
  </div>;
}

export { SearchField, SearchSelect };
