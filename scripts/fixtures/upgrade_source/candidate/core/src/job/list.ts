// ── excerpt · packages/core/src/job/list.ts lines 90–97 · upstream v2.2.6 dc2ffcf ──
      seen.add(row.notification_id)
      const live = active.get(row.id)
      const sameGeneration = live?.info.notificationID === row.notification_id
      const status = sameGeneration ? live.info.status : row.status
      const completed = sameGeneration
        ? live.info.completed_at
        : row.status !== "running"
          ? row.time_updated
