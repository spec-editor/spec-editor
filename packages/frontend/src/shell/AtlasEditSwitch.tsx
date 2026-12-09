import styles from "./AtlasEditSwitch.module.css";

type AtlasEditSwitchProps = {
  checked: boolean;
  onChange: (checked: boolean) => void;
};

/** @implements COM-1918 — host-themed switch; native checkbox keeps keyboard and label semantics. */
export function AtlasEditSwitch({ checked, onChange }: AtlasEditSwitchProps) {
  return (
    <label className={styles.toggle} data-spec-id="CON-190" data-testid="atlas-edit-toggle">
      <input
        type="checkbox"
        role="switch"
        className={styles.input}
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className={styles.track} aria-hidden="true">
        <span className={styles.knob} />
      </span>
      Edit
    </label>
  );
}
