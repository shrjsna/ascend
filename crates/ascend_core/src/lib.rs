//! Ascend Core (Rust PyO3 extension):
//!   1. `SkillMatcher`: single-pass linear-time Aho-Corasick skill extractor with word boundaries.
//!   2. `CandidatePool`: bitset popcount + rayon parallel team-candidate scoring with O(n) top-k
//!      selection (`select_nth_unstable_by`), releasing Python's GIL (`py.allow_threads`).

use std::collections::HashSet;

use aho_corasick::{AhoCorasick, MatchKind};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use rayon::prelude::*;

const WORDS: usize = 16; // 16 * 64 = 1,024 canonical skills per bitset
type Bits = [u64; WORDS];

#[inline(always)]
fn bit_intersection(a: &Bits, b: &Bits) -> u32 {
    let mut sum = 0u32;
    for i in 0..WORDS {
        sum += (a[i] & b[i]).count_ones();
    }
    sum
}

#[pyclass(frozen)]
pub struct SkillMatcher {
    ac: AhoCorasick,
    skill_ids: Vec<u16>,
}

#[pymethods]
impl SkillMatcher {
    #[new]
    fn new(aliases: Vec<(String, u16)>) -> PyResult<Self> {
        let (pats, ids): (Vec<_>, Vec<_>) = aliases.into_iter().unzip();
        let ac = AhoCorasick::builder()
            .ascii_case_insensitive(true)
            .match_kind(MatchKind::LeftmostLongest)
            .build(&pats)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self { ac, skill_ids: ids })
    }

    /// Return sorted unique skill IDs present in `text` (GIL released).
    fn extract(&self, py: Python<'_>, text: &str) -> Vec<u16> {
        py.allow_threads(|| {
            let bytes = text.as_bytes();
            let is_word = |b: u8| b.is_ascii_alphanumeric() || b == b'+' || b == b'#';
            let mut out: Vec<u16> = self
                .ac
                .find_iter(text)
                .filter(|m| {
                    (m.start() == 0 || !is_word(bytes[m.start() - 1]))
                        && (m.end() == bytes.len() || !is_word(bytes[m.end()]))
                })
                .map(|m| self.skill_ids[m.pattern().as_usize()])
                .collect();
            out.sort_unstable();
            out.dedup();
            out
        })
    }
}

#[pyclass(frozen)]
pub struct CandidatePool {
    ids: Vec<String>,
    skills: Vec<Bits>,
    goals: Vec<u16>,
    levels: Vec<u8>,
}

#[pymethods]
impl CandidatePool {
    #[new]
    fn new(ids: Vec<String>, skills: Vec<Vec<u64>>, goals: Vec<u16>, levels: Vec<u8>) -> Self {
        let packed = skills
            .into_iter()
            .map(|v| {
                let mut b = [0u64; WORDS];
                let n = v.len().min(WORDS);
                b[..n].copy_from_slice(&v[..n]);
                b
            })
            .collect();
        Self { ids, skills: packed, goals, levels }
    }

    /// Rank candidates in O(n) via bitset popcount + rayon + select_nth_unstable_by.
    fn rank(
        &self,
        py: Python<'_>,
        needed: Vec<u64>,
        team_goals: u16,
        team_avg_level: f32,
        exclude: Vec<usize>,
        k: usize,
    ) -> Vec<(String, f32, u32)> {
        let mut need = [0u64; WORDS];
        let n = needed.len().min(WORDS);
        need[..n].copy_from_slice(&needed[..n]);
        let need_n = bit_intersection(&need, &need).max(1) as f32;
        let ex: HashSet<usize> = exclude.into_iter().collect();

        py.allow_threads(|| {
            let mut scored: Vec<(usize, f32, u32)> = (0..self.ids.len())
                .into_par_iter()
                .with_min_len(512)
                .filter(|i| !ex.contains(i))
                .map(|i| {
                    let cov = bit_intersection(&self.skills[i], &need);
                    let g_and = (self.goals[i] & team_goals).count_ones() as f32;
                    let g_or = (self.goals[i] | team_goals).count_ones().max(1) as f32;
                    let bal = 1.0 - ((self.levels[i] as f32 - team_avg_level).abs() / 4.0).min(1.0);
                    let score = 0.5 * (cov as f32 / need_n) + 0.3 * (g_and / g_or) + 0.2 * bal;
                    (i, score, cov)
                })
                .collect();

            let top = k.min(scored.len());
            if top == 0 {
                return vec![];
            }
            scored.select_nth_unstable_by(top - 1, |a, b| b.1.total_cmp(&a.1));
            scored.truncate(top);
            scored.sort_unstable_by(|a, b| b.1.total_cmp(&a.1));
            scored.into_iter().map(|(i, s, c)| (self.ids[i].clone(), s, c)).collect()
        })
    }
}

#[pymodule]
fn ascend_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<SkillMatcher>()?;
    m.add_class::<CandidatePool>()?;
    Ok(())
}
