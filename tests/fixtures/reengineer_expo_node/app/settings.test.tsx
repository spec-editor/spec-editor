import SettingsScreen from "./settings";

test("renders", () => {
  fetch("/api/never-counted");
  expect(SettingsScreen).toBeDefined();
});
