# Roadmap

Small, ordered tasks to get Clipper ready to show publicly. The repo stays private until the owner decides to publish.

- [x] 1. Add MIT LICENSE and responsible-use notice
- [x] 2. Review screenshots (Blender CC BY films only) and tighten `.gitignore`
- [x] 3. English README (Spanish kept in README.es.md)
- [x] 4. Technical decisions doc (`docs/technical-decisions.md`)
- [x] 5. Baseline: `check.sh` passes (584 backend / frontend OK)
- [x] 6. CI with GitHub Actions
- [x] 7. Demo GIF from Blender test media
- [ ] 8. Selection benchmark: hand-labelled dataset and precision metrics
- [ ] 9. Ollama vs OpenAI comparison (cost, latency, quality) using the benchmark
- [ ] 10. Split the largest modules in `services/` and `api/`; add type hints
- [ ] 11. Demo mode with precomputed output (no Ollama/Whisper needed)
- [x] 12. CONTRIBUTING guide
- [ ] 13. Documented LLM provider abstraction with tests
- [ ] 14. API contract tests (OpenAPI) and job error states
- [ ] 15. Tag v0.1.0 with CHANGELOG before going public
