import { Switch } from "react-native";

export default function SettingsScreen() {
  const save = (on: boolean) =>
    fetch("/api/settings", { method: "PUT", body: JSON.stringify({ on }) });
  return <Switch onValueChange={save} />;
}
