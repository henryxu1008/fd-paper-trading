import { createContext } from "react";

export const SupportChatContext = createContext<((trigger: HTMLElement) => void) | null>(null);
