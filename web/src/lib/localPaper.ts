/// <reference types="vite/client" />

export const PAPER_EXCHANGE = import.meta.env.MODE === "paper-exchange";
export const LOCAL_PAPER = import.meta.env.MODE === "local-paper" || PAPER_EXCHANGE;
