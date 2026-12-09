import { useEffect } from "react";
import { FlatList } from "react-native";

export default function PostsScreen() {
  useEffect(() => {
    fetch("/api/posts");
  }, []);
  return <FlatList data={[]} renderItem={() => null} />;
}
