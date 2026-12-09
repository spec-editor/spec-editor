const express = require("express");

const app = express();
app.use(express.json());

app.post("/api/login", (req, res) => res.json({ token: "t" }));
app.get("/api/posts", (req, res) => res.json([]));
app.get("/api/posts/:id", (req, res) => res.json({ id: req.params.id }));
app.put("/api/settings", (req, res) => res.json(req.body));

app.listen(3000);
