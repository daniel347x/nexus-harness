// ── excerpt · packages/core/src/job/list.ts lines 136–138 · upstream v2.6.6 bd15a6c ──
      const status = sameGeneration ? live.info.status : row.status
      const completed = sameGeneration
        ? live.info.completed_at
