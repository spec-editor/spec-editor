import { Button } from "react-native";

export default function LoginScreen() {
  const signIn = () => fetch("/api/login", { method: "POST" });
  return <Button title="Sign in" onPress={signIn} />;
}
