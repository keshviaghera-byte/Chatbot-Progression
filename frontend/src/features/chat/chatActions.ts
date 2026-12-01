import { createContext } from "react";

/** Chat actions the message components need (retry lives outside assistant-ui's model). */
export const ChatActionsContext = createContext<{
  retry: (assistantId: string) => void;
  isRunning: boolean;
  /** V4 step 5: the customer's decision on an action card (resolves when the server answered). */
  decide: (actionId: string, confirm: boolean) => Promise<void>;
}>({
  retry: () => {},
  isRunning: false,
  decide: async () => {},
});
