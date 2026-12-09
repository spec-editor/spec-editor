import { useLocalSearchParams } from "expo-router";
import { Text } from "react-native";

export default function PostScreen() {
  const { id } = useLocalSearchParams();
  fetch(`/api/posts/${id}`);
  return <Text>{id}</Text>;
}
