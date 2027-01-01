"use client";

import { createContext, useContext, useEffect } from "react";

export const AssistantTask = createContext<((taskId: string) => void) | null>(null);

export function canUseAssistant(role?: string) {
  return role === "录入员" || role === "绘图员" || role === "超级管理员";
}

// Share a reference, never unsaved fields, attached photos or the page DOM.
export function useAssistantTask(taskId?: string | null) {
  const setTask = useContext(AssistantTask);
  useEffect(() => {
    if (!setTask || !taskId) return;
    setTask(taskId);
    return () => setTask("");
  }, [setTask, taskId]);
}
