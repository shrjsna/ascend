"""Seed skill taxonomy and skill graph edges.

This is a curated starting point. In production it lives in the `skills` and
`skill_edges` tables and `cooccur` edges are learned (PMI) from profiles + JDs.
"""

from __future__ import annotations

# slug, display name, category, difficulty (cost to learn from scratch), aliases
SKILLS: list[tuple[str, str, str, float, list[str]]] = [
    # frontend
    ("html", "HTML", "frontend", 1.0, ["html5"]),
    ("css", "CSS", "frontend", 1.0, ["css3", "scss", "sass"]),
    ("javascript", "JavaScript", "frontend", 2.0, ["js", "ecmascript", "es6"]),
    ("typescript", "TypeScript", "frontend", 1.5, ["ts"]),
    ("react", "React", "frontend", 2.0, ["reactjs", "react.js"]),
    ("nextjs", "Next.js", "frontend", 1.5, ["next.js", "next js"]),
    ("vue", "Vue", "frontend", 2.0, ["vuejs", "vue.js"]),
    ("angular", "Angular", "frontend", 2.5, ["angularjs"]),
    ("tailwind", "Tailwind CSS", "frontend", 0.8, ["tailwindcss", "tailwind css"]),
    # backend
    ("nodejs", "Node.js", "backend", 1.5, ["node.js", "node js", "node"]),
    ("express", "Express", "backend", 1.0, ["expressjs", "express.js"]),
    ("nestjs", "NestJS", "backend", 1.5, ["nest.js"]),
    ("python", "Python", "backend", 2.0, ["python3"]),
    ("fastapi", "FastAPI", "backend", 1.0, ["fast api"]),
    ("django", "Django", "backend", 2.0, []),
    ("flask", "Flask", "backend", 1.0, []),
    ("java", "Java", "backend", 3.0, []),
    ("spring", "Spring Boot", "backend", 2.5, ["spring boot", "springboot"]),
    ("golang", "Go", "backend", 2.5, ["go lang"]),
    ("rust", "Rust", "backend", 4.0, []),
    ("cpp", "C++", "backend", 4.0, ["c++", "cplusplus"]),
    ("sql", "SQL", "backend", 1.5, []),
    ("postgresql", "PostgreSQL", "backend", 1.5, ["postgres", "psql"]),
    ("mongodb", "MongoDB", "backend", 1.0, ["mongo"]),
    ("redis", "Redis", "backend", 1.0, []),
    ("graphql", "GraphQL", "backend", 1.5, []),
    ("rest_api", "REST APIs", "backend", 1.0, ["rest api", "rest apis", "restful"]),
    # devops / cloud
    ("git", "Git", "devops", 0.8, ["github", "gitlab"]),
    ("linux", "Linux", "devops", 1.5, ["unix", "bash"]),
    ("docker", "Docker", "devops", 1.5, ["containerization"]),
    ("kubernetes", "Kubernetes", "devops", 3.0, ["k8s"]),
    ("aws", "AWS", "devops", 2.5, ["amazon web services", "ec2", "aws lambda"]),
    ("gcp", "Google Cloud", "devops", 2.5, ["google cloud", "gcp"]),
    ("ci_cd", "CI/CD", "devops", 1.5, ["ci/cd", "github actions", "jenkins"]),
    # ml / data
    ("numpy", "NumPy", "ml", 1.0, []),
    ("pandas", "pandas", "ml", 1.0, []),
    ("scikit_learn", "scikit-learn", "ml", 1.5, ["scikit-learn", "sklearn"]),
    ("machine_learning", "Machine Learning", "ml", 3.0, ["ml", "machine learning"]),
    ("deep_learning", "Deep Learning", "ml", 3.0, ["deep learning", "neural networks"]),
    ("pytorch", "PyTorch", "ml", 2.0, ["torch"]),
    ("tensorflow", "TensorFlow", "ml", 2.0, ["keras"]),
    ("nlp", "NLP", "ml", 2.5, ["natural language processing"]),
    ("computer_vision", "Computer Vision", "ml", 2.5, ["computer vision", "opencv"]),
    ("llm", "LLMs", "ml", 2.0, ["large language models", "llms", "langchain", "rag"]),
    # design
    ("figma", "Figma", "design", 1.0, []),
    ("ui_design", "UI Design", "design", 2.0, ["ui design", "ui/ux", "visual design"]),
    ("ux_research", "UX Research", "design", 2.0, ["ux research", "user research", "ux"]),
    # mobile
    ("flutter", "Flutter", "mobile", 2.0, ["dart"]),
    ("react_native", "React Native", "mobile", 1.5, ["react native", "react-native"]),
    ("kotlin", "Kotlin", "mobile", 2.5, ["android"]),
    ("swift", "Swift", "mobile", 2.5, ["ios", "swiftui"]),
]

# (a, b, weight) undirected "can partially substitute / closely related"
RELATED: list[tuple[str, str, float]] = [
    ("react", "nextjs", 0.85), ("react", "vue", 0.6), ("react", "angular", 0.5),
    ("vue", "angular", 0.5), ("react", "react_native", 0.7), ("javascript", "typescript", 0.85),
    ("html", "css", 0.7), ("css", "tailwind", 0.75), ("nodejs", "express", 0.85),
    ("express", "nestjs", 0.7), ("nodejs", "nestjs", 0.7), ("fastapi", "flask", 0.75),
    ("flask", "django", 0.6), ("fastapi", "django", 0.55), ("java", "kotlin", 0.6),
    ("java", "spring", 0.8), ("sql", "postgresql", 0.9), ("postgresql", "mongodb", 0.35),
    ("rest_api", "graphql", 0.55), ("rest_api", "express", 0.5), ("rest_api", "fastapi", 0.5),
    ("docker", "kubernetes", 0.7), ("aws", "gcp", 0.7), ("docker", "ci_cd", 0.5),
    ("linux", "docker", 0.45), ("pytorch", "tensorflow", 0.8), ("numpy", "pandas", 0.8),
    ("machine_learning", "scikit_learn", 0.8), ("machine_learning", "deep_learning", 0.75),
    ("deep_learning", "pytorch", 0.8), ("deep_learning", "tensorflow", 0.8),
    ("nlp", "llm", 0.75), ("deep_learning", "nlp", 0.6), ("deep_learning", "computer_vision", 0.6),
    ("figma", "ui_design", 0.8), ("ui_design", "ux_research", 0.6), ("flutter", "react_native", 0.6),
    ("kotlin", "swift", 0.4), ("rust", "cpp", 0.6), ("golang", "rust", 0.4), ("redis", "postgresql", 0.3),
]

# (prerequisite, skill, cost to learn `skill` once `prerequisite` is known)
PREREQUISITES: list[tuple[str, str, float]] = [
    ("html", "css", 0.8), ("javascript", "typescript", 1.0), ("javascript", "react", 1.5),
    ("html", "react", 2.0), ("react", "nextjs", 1.0), ("javascript", "vue", 1.5),
    ("typescript", "angular", 2.0), ("css", "tailwind", 0.5), ("javascript", "nodejs", 1.0),
    ("nodejs", "express", 0.6), ("typescript", "nestjs", 1.2), ("express", "nestjs", 1.0),
    ("python", "fastapi", 0.8), ("python", "django", 1.5), ("python", "flask", 0.7),
    ("java", "spring", 2.0), ("sql", "postgresql", 0.8), ("linux", "docker", 1.0),
    ("docker", "kubernetes", 2.0), ("linux", "aws", 2.0), ("docker", "aws", 1.8),
    ("git", "ci_cd", 1.0), ("docker", "ci_cd", 1.0), ("python", "numpy", 0.7),
    ("numpy", "pandas", 0.7), ("numpy", "scikit_learn", 1.0), ("scikit_learn", "machine_learning", 2.0),
    ("machine_learning", "deep_learning", 2.0), ("python", "pytorch", 1.8), ("deep_learning", "pytorch", 1.0),
    ("deep_learning", "tensorflow", 1.0), ("deep_learning", "nlp", 1.5), ("deep_learning", "computer_vision", 1.5),
    ("nlp", "llm", 1.0), ("python", "llm", 2.0), ("figma", "ui_design", 1.5),
    ("react", "react_native", 1.0), ("javascript", "react_native", 2.0), ("java", "kotlin", 1.5),
    ("rest_api", "graphql", 1.0), ("javascript", "rest_api", 1.0), ("python", "rest_api", 1.0),
]
